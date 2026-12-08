(() => {
    'use strict';

    const DASH_VERSION = '5.2.1';
    const DEFAULT_LOGGER_URL = '/telemetry/log';
    const SAMPLE_INTERVAL_MS = 1000;

    const video = document.getElementById('videoPlayer');
    const strategyEl = document.getElementById('abrStrategy');
    const profileEl = document.getElementById('profile');
    const runEl = document.getElementById('runNumber');
    const manifestEl = document.getElementById('manifestUrl');
    const startButton = document.getElementById('startButton');
    const stopButton = document.getElementById('stopButton');
    const statusEl = document.getElementById('status');

    const ui = {
        runId: document.getElementById('runId'),
        bitrate: document.getElementById('bitrate'),
        buffer: document.getElementById('buffer'),
        throughput: document.getElementById('throughput'),
        switches: document.getElementById('switches'),
        stalls: document.getElementById('stalls')
    };

    let pendingTelemetry = new Set();
    let telemetryFailures = 0;
    let finished = false;
    let player = null;
    let run = null;
    let sampleTimer = null;
    let stallStartMono = null;
    let hasPlayed = false;
    let lastQualityKey = null;
    let switchCount = 0;
    let stallCount = 0;

    function getLoggerUrl() {
        const params = new URLSearchParams(window.location.search);
        return params.get('logger') || DEFAULT_LOGGER_URL;
    }

    function nowIso() {
        return new Date().toISOString();
    }

    function finiteOrNull(value) {
        if (value == null || value === "") return null;
        const n = Number(value);
        return Number.isFinite(n) ? n : null;
    }

    function safeDetails(value) {
        if (value == null) return null;
        try {
            return JSON.parse(JSON.stringify(value));
        } catch (_error) {
            return { summary: String(value).slice(0, 512) };
        }
    }

    function getHttpProtocol() {
        const resources = performance.getEntriesByType('resource');
        for (let i = resources.length - 1; i >= 0; i -= 1) {
            const entry = resources[i];
            if (entry.name.includes('/dash/') && entry.nextHopProtocol) {
                return entry.nextHopProtocol;
            }
        }
        return null;
    }

    function getRepresentationState() {
        if (!player) {
            return { bitrateKbps: null, qualityIndex: null, representationId: null };
        }

        try {
            const current = player.getCurrentRepresentationForType('video');
            const representations = player.getRepresentationsByType('video') || [];
            if (!current) {
                return { bitrateKbps: null, qualityIndex: null, representationId: null };
            }

            const sorted = [...representations].sort((a, b) =>
                Number(a.bitrateInKbit || 0) - Number(b.bitrateInKbit || 0)
            );
            let qualityIndex = sorted.findIndex((r) => String(r.id) === String(current.id));
            if (qualityIndex < 0) {
                qualityIndex = sorted.findIndex((r) => Number(r.bitrateInKbit) === Number(current.bitrateInKbit));
            }

            return {
                bitrateKbps: finiteOrNull(current.bitrateInKbit),
                qualityIndex: qualityIndex >= 0 ? qualityIndex : null,
                representationId: current.id == null ? null : String(current.id)
            };
        } catch (_error) {
            return { bitrateKbps: null, qualityIndex: null, representationId: null };
        }
    }

    function snapshot() {
        const rep = getRepresentationState();
        let buffer = null;
        let throughput = null;

        if (player) {
            try { buffer = finiteOrNull(player.getBufferLength('video')); } catch (_error) {}
            try { throughput = finiteOrNull(player.getAverageThroughput('video')); } catch (_error) {}
        }

        return {
            playback_time_s: finiteOrNull(video.currentTime),
            buffer_level_s: buffer,
            bitrate_kbps: rep.bitrateKbps,
            quality_index: rep.qualityIndex,
            representation_id: rep.representationId,
            throughput_kbps: throughput,
            http_protocol: getHttpProtocol()
        };
    }

    function updateUi(state = snapshot()) {
        ui.bitrate.textContent = state.bitrate_kbps == null ? '- kbps' : `${Math.round(state.bitrate_kbps)} kbps`;
        ui.buffer.textContent = state.buffer_level_s == null ? '- s' : `${state.buffer_level_s.toFixed(2)} s`;
        ui.throughput.textContent = state.throughput_kbps == null ? '- kbps' : `${Math.round(state.throughput_kbps)} kbps`;
        ui.switches.textContent = String(switchCount);
        ui.stalls.textContent = String(stallCount);
    }

    function postEvent(eventType, extra = {}) {
        const task = sendEvent(eventType, extra);
        pendingTelemetry.add(task);
        task.finally(() => pendingTelemetry.delete(task));
        return task;
    }

    async function sendEvent(eventType, extra = {}) {
        if (!run) return;
        if (finished && !['playback_ended', 'experiment_stop'].includes(eventType)) return;

        const state = snapshot();
        const payload = {
            client_timestamp_utc: nowIso(),
            client_monotonic_ms: performance.now(),
            run_id: run.runId,
            abr_strategy: run.strategy,
            profile: run.profile,
            run_number: run.runNumber,
            dash_version: player ? player.getVersion() : DASH_VERSION,
            manifest_url: run.manifestUrl,
            event_type: eventType,
            media_type: extra.media_type || 'video',
            playback_time_s: state.playback_time_s,
            buffer_level_s: state.buffer_level_s,
            bitrate_kbps: state.bitrate_kbps,
            quality_index: state.quality_index,
            representation_id: state.representation_id,
            throughput_kbps: state.throughput_kbps,
            stall_duration_s: extra.stall_duration_s ?? null,
            segment_index: extra.segment_index ?? null,
            segment_type: extra.segment_type ?? null,
            http_protocol: state.http_protocol,
            details: safeDetails(extra.details)
        };

        try {
            const response = await fetch(getLoggerUrl(), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            if (!response.ok) {
                throw new Error(`logger returned HTTP ${response.status}`);
            }
        } catch (error) {
            telemetryFailures += 1;
            console.error('Telemetry logging failed:', error);
            statusEl.textContent = `Streaming continues, but telemetry failed: ${error.message}`;
        }
    }

    function applyAbrStrategy(strategy) {
        const rules = {
            throughputRule: { active: strategy === 'throughput' || strategy === 'dynamic' },
            bolaRule: { active: strategy === 'bola' || strategy === 'dynamic' },

            // Disable auxiliary decision rules so the experiment isolates the two
            // ABR mechanisms named in the proposal. They can be re-enabled later
            // for a separate "default dash.js" control experiment.
            insufficientBufferRule: { active: false },
            switchHistoryRule: { active: false },
            droppedFramesRule: { active: false },
            abandonRequestsRule: { active: false },
            l2ARule: { active: false },
            loLPRule: { active: false }
        };

        player.updateSettings({
            streaming: {
                abr: {
                    autoSwitchBitrate: { video: true, audio: true },
                    initialBitrate: { video: 300, audio: -1 },
                    hybridSwitchBufferTime: 12,
                    rules
                },
                buffer: {
                    bufferTimeDefault: 20,
                    bufferTimeAtTopQuality: 30,
                    bufferTimeAtTopQualityLongForm: 30
                }
            }
        });
    }

    function registerEvents() {
        const E = dashjs.MediaPlayer.events;

        player.on(E.QUALITY_CHANGE_RENDERED, (e) => {
            if (e && e.mediaType && e.mediaType !== 'video') return;
            const state = snapshot();
            const qualityKey = `${state.quality_index}:${state.bitrate_kbps}`;
            if (lastQualityKey !== null && qualityKey !== lastQualityKey) {
                switchCount += 1;
            }
            lastQualityKey = qualityKey;
            updateUi(state);
            postEvent('quality_change_rendered');
        });

        player.on(E.BUFFER_LEVEL_UPDATED, (e) => {
            if (e && e.mediaType && e.mediaType !== 'video') return;
            updateUi();
            postEvent('buffer_level_updated');
        });

        player.on(E.BUFFER_EMPTY, (e) => {
            if (e && e.mediaType && e.mediaType !== 'video') return;
            if (hasPlayed && stallStartMono === null) {
                stallStartMono = performance.now();
                stallCount += 1;
            }
            updateUi();
            postEvent('buffer_empty');
        });

        player.on(E.BUFFER_LOADED, (e) => {
            if (e && e.mediaType && e.mediaType !== 'video') return;
            let stallDuration = null;
            if (stallStartMono !== null) {
                stallDuration = Math.max(0, (performance.now() - stallStartMono) / 1000);
                stallStartMono = null;
            }
            updateUi();
            postEvent('buffer_loaded', { stall_duration_s: stallDuration });
            if (stallDuration !== null) {
                postEvent('stall_end', { stall_duration_s: stallDuration });
            }
        });

        // Explicitly hook PLAYBACK_STARTED as required by the project specification.
        player.on(E.PLAYBACK_STARTED, () => {
            postEvent('playback_started');
        });

        // PLAYBACK_PLAYING is also recorded because dash.js defines it as the event
        // that includes the first actual playback start. That makes startup-delay
        // measurement reliable across dash.js releases and browser behavior.
        player.on(E.PLAYBACK_PLAYING, () => {
            if (!hasPlayed) {
                hasPlayed = true;
                postEvent('playback_first_frame');
            } else {
                postEvent('playback_playing');
            }

            if (stallStartMono !== null) {
                const stallDuration = Math.max(0, (performance.now() - stallStartMono) / 1000);
                stallStartMono = null;
                postEvent('stall_end', { stall_duration_s: stallDuration });
            }
        });

        player.on(E.FRAGMENT_LOADING_COMPLETED, (e) => {
            const req = e && e.request ? e.request : null;
            if (!req || (req.mediaType && req.mediaType !== 'video')) return;
            const type = req.type == null ? '' : String(req.type);
            if (!type.toLowerCase().includes('media')) return;
            postEvent('segment_downloaded', {
                media_type: req.mediaType || 'video',
                segment_index: req.index ?? null,
                segment_type: type
            });
        });

        player.on(E.ERROR, (e) => {
            postEvent('player_error', { details: e || null });
            console.error('dash.js error:', e);
        });

        // One DOM listener is registered outside this function, across player resets.
    }

    async function startExperiment() {
        if (typeof dashjs === 'undefined') {
            statusEl.textContent = 'dash.js is not available. Run setup_topology.sh stage to install the pinned local library.';
            return;
        }

        const strategy = strategyEl.value;
        const profile = profileEl.value;
        const runNumber = Math.min(5, Math.max(1, Number(runEl.value) || 1));
        const manifestUrl = manifestEl.value.trim() || '/dash/stream.mpd';
        let runId;
        startButton.disabled = true;
        try {
            const response = await fetch('/telemetry/begin', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({profile, strategy, run_number: runNumber})
            });
            const result = await response.json();
            if (!response.ok) throw new Error(result.error || 'Lab setup failed');
            runId = result.run_id;
        } catch (error) {
            statusEl.textContent = `Cannot start experiment: ${error.message}`;
            startButton.disabled = false;
            return;
        }
        telemetryFailures = 0;
        finished = false;
        window.labRunResult = undefined;

        run = { strategy, profile, runNumber, manifestUrl, runId };
        ui.runId.textContent = runId;
        switchCount = 0;
        stallCount = 0;
        lastQualityKey = null;
        stallStartMono = null;
        hasPlayed = false;

        startButton.disabled = true;
        stopButton.disabled = false;
        strategyEl.disabled = true;
        profileEl.disabled = true;
        runEl.disabled = true;
        manifestEl.disabled = true;

        player = dashjs.MediaPlayer().create();
        applyAbrStrategy(strategy);
        registerEvents();


        statusEl.textContent = `Starting ${runId}...`;
        // Do not await the logger request here: startup delay must measure player/network
        // startup, not the telemetry server's POST round-trip time.
        postEvent('experiment_start', {
            details: { user_agent: navigator.userAgent, page_url: window.location.href }
        });

        player.initialize(video, manifestUrl, false);
        sampleTimer = window.setInterval(() => {
            updateUi();
            postEvent('sample');
        }, SAMPLE_INTERVAL_MS);

        try {
            await video.play();
            statusEl.textContent = `Running ${runId} with ${strategy} ABR.`;
        } catch (error) {
            statusEl.textContent = `Press the video's Play control to begin: ${error.message}`;
        }
    }

    async function stopExperiment() {
        if (run) {
            if (stallStartMono !== null) {
                const stallDuration = Math.max(0, (performance.now() - stallStartMono) / 1000);
                stallStartMono = null;
                await postEvent('stall_end', { stall_duration_s: stallDuration });
            }
            if (!finished) await finishExperiment(false);
        }

        if (sampleTimer !== null) {
            clearInterval(sampleTimer);
            sampleTimer = null;
        }
        if (player) {
            player.reset();
            player = null;
        }

        video.removeAttribute('src');
        video.load();
        run = null;
        startButton.disabled = false;
        stopButton.disabled = true;
        strategyEl.disabled = false;
        profileEl.disabled = false;
        runEl.disabled = false;
        manifestEl.disabled = false;
        statusEl.textContent = 'Reset complete. Ready for the next run.';
    }

    async function finishExperiment(completed) {
        if (!run || finished) return;
        finished = true;
        clearInterval(sampleTimer);
        sampleTimer = null;
        await postEvent(completed ? 'playback_ended' : 'experiment_stop');
        await Promise.all([...pendingTelemetry]);
        try {
            const response = await fetch('/telemetry/finish', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({run_id: run.runId, completed,
                    telemetry_failures: telemetryFailures})
            });
            if (!response.ok) throw new Error(await response.text());
            const result = await response.json();
            window.labRunResult = {completed: result.completed, telemetryFailures, runId: run.runId};
            statusEl.textContent = result.error || telemetryFailures
                ? `Run saved with errors. Repeat this run. ${result.error || ''}`
                : 'Run saved. Use Stop / reset before starting another run.';
        } catch (error) {
            statusEl.textContent = `Could not finalize run: ${error.message}`;
        }
    }
    video.addEventListener('ended', () => finishExperiment(true));
    startButton.addEventListener('click', startExperiment);
    stopButton.addEventListener('click', stopExperiment);
    updateUi({ bitrate_kbps: null, buffer_level_s: null, throughput_kbps: null });
})();
