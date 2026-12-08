"""Build the eight-page technical report using measured session outputs."""
import csv
import json
from pathlib import Path
import sys
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.graphics.shapes import Drawing, Rect, Line, String
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak, Table, TableStyle, Image


def build(session):
    session = Path(session)
    styles = getSampleStyleSheet()
    story = []
    status = json.loads((session / 'completion.json').read_text())

    def para(text, style='BodyText'):
        story.append(Paragraph(escape(text), styles[style]))
        story.append(Spacer(1, 9))

    def page(title):
        if story:
            story.append(PageBreak())
        para(title, 'Heading1')

    def table(data, widths):
        cells = [[Paragraph(escape(str(cell)), styles['BodyText']) for cell in row] for row in data]
        item = Table(cells, colWidths=widths, repeatRows=1)
        item.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#dfe8ef')),
            ('GRID', (0, 0), (-1, -1), .3, colors.grey), ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6)]))
        story.append(item)

    page('Adaptive Bitrate Video Streaming with DASH')
    para('CS3001 Computer Networks | Fall 2026 | Project 25', 'Heading2')
    para('Throughput-based, BOLA and dynamic ABR across a routed Linux namespace network.')
    table([['Team member', 'Student ID'], ['Syed Rafay Mehdi', '24K-0866'],
           ['Muhammad Saim Noman', '24K-0808'], ['Huzaifa Nadeem', '24K-0533']], [300, 190])
    para(f'Session {session.name}. Validated matrix coverage is {status["complete_runs"]}/45 runs.')
    para('Submission status is COMPLETE EXPERIMENT MATRIX.' if not status['missing'] else
         'Submission status is INCOMPLETE EXPERIMENT MATRIX. Complete missing runs before submitting measured conclusions.')
    para('The experiment compares the quality, buffering and switching behavior of three production dash.js ABR strategies under controlled bandwidth schedules. FFmpeg encodes one source into five aligned representations. The origin serves media through two routed namespaces, and player telemetry and packet traces provide independent evidence.')
    page('Architecture and addressing')
    para('Windows or Linux browser -> localhost TCP bridge -> client -> R1 -> R2 -> Nginx server')
    diagram = Drawing(490, 88)
    nodes = [('Client', '10.0.1.10'), ('Router R1', '.1.1 / .2.1'),
             ('Router R2', '.2.2 / .3.1'), ('Nginx', '10.0.3.10')]
    for index, (label, address) in enumerate(nodes):
        x = index * 127
        diagram.add(Rect(x, 27, 108, 48, fillColor=colors.HexColor('#eaf2f7'), strokeColor=colors.HexColor('#41647a')))
        diagram.add(String(x + 54, 57, label, textAnchor='middle', fontSize=11))
        diagram.add(String(x + 54, 40, address, textAnchor='middle', fontSize=9))
        if index < 3:
            diagram.add(Line(x + 108, 51, x + 127, 51))
    for index, subnet in enumerate(['10.0.1.0/24', '10.0.2.0/30', '10.0.3.0/24']):
        diagram.add(String(115 + index * 127, 10, subnet, textAnchor='middle', fontSize=8))
    story.append(diagram)
    table([['Node / interface', 'Address'], ['Client c0', '10.0.1.10/24'], ['R1 r1lan', '10.0.1.1/24'],
           ['R1 r1wan', '10.0.2.1/30'], ['R2 r2wan', '10.0.2.2/30'], ['R2 r2lan', '10.0.3.1/24'],
           ['Server s0', '10.0.3.10/24']], [245, 245])
    para('Client and server use their adjacent router as the default gateway. R1 routes 10.0.3.0/24 via 10.0.2.2. R2 routes 10.0.1.0/24 via 10.0.2.1. Both routers enable IPv4 forwarding.')
    para('HTTP/1.1 uses TCP 8080. HTTPS with HTTP/2 uses TCP 8443. Nginx forwards /telemetry/ to Waitress on server-loopback TCP 5001. The byte-preserving localhost bridge opens its upstream TCP connection inside the client namespace. All origin traffic therefore traverses both routers. The bridge adds a host-side TCP connection whose cost is common to all strategies.')
    para('Actual routing tables and ICMP traceroute are saved in evidence/routing-and-traceroute.txt.')
    page('Media encoding and adaptive selection')
    table([['Video bitrate', 'Resolution'], ['300 kbps', '320 x 180'], ['750 kbps', '640 x 360'],
           ['1500 kbps', '960 x 540'], ['2500 kbps', '1280 x 720'], ['4000 kbps', '1920 x 1080']], [245, 245])
    para('The supplied source has a container duration of 192.743 seconds. FFmpeg verifies the source on setup. H.264 video and AAC audio are packaged as fragmented MP4 with a static MPD. Two-second segments use aligned closed GOPs. The 1080p rendition upscales the supplied 720p video for the prescribed bitrate ladder.')
    para('Throughput ABR enables throughputRule. BOLA enables bolaRule. Dynamic enables both and dash.js switches according to buffer occupancy. Auxiliary ABR rules are disabled for this controlled comparison. Every run starts at 300 kbps. The pinned dash.js version is 5.2.1.')
    para('The browser initializes the player after the server acknowledges the selected network profile. Startup measurement begins immediately before initializing playback. The profile timeline starts at the router immediately before that acknowledgement.')
    page('Experimental method')
    table([['Profile', 'Capacity on R1-R2 in both directions'], ['A', '5 Mbps throughout'],
           ['B', '10 Mbps for 30 s, 1 Mbps for 30 s, then 6 Mbps'],
           ['C', '800 kbps and 4 Mbps alternating every 10 s']], [70, 420])
    para('Each profile is evaluated with throughput, BOLA and dynamic, with five successful repetitions per combination. The complete matrix contains 45 runs per selected delivery protocol. HTTP/1.1 is the primary matrix. HTTP/2 can be run as a separate optional matrix.')
    para('HTB enforces capacity and a child netem queue sets zero added delay and loss. These schedule values are implementation choices consistent with the three required conditions. The launcher records actual transition timestamps. Each automated run uses a fresh browser context, a muted video, and a full playback to the end.')
    para('Runs interrupted by reset, missing heartbeats, controller failures or browser telemetry failures are excluded. Unique attempt IDs preserve reruns. Analysis keeps the latest successful attempt for each profile, strategy and repetition. A separate session keeps protocol matrices separate.')
    para('Packet capture runs on the R2 transit interface. A session capture includes page-load handshakes, and each run has its own capture. Capture files are converted to pcapng during finalization.')
    page('Metrics and definitions')
    para('Startup delay is the client monotonic-time difference between experiment_start and playback_first_frame. Rebuffer time sums completed stall intervals after initial playback. Rebuffer ratio is stall time divided by playback duration plus stall time. Quality switches count changes in rendered representation, excluding initial selection.')
    para('Average bitrate is weighted over media playback time. QoE uses rendered bitrate samples grouped into two-second media intervals, q(R) = ln(R / 300 kbps), with a stall penalty of 4.3 per second and a switch penalty of 1.0 times the absolute change in q. These explicit coefficients are implementation choices. Compare the score only across equal-length source playback.')
    para('Bandwidth utilization uses captured server TCP payload bytes, excluding packets flagged as retransmissions, divided by the time integral of configured link capacity over the capture payload interval. It includes application and TLS overhead and is an estimate based on the capture. The selected-bitrate/capacity ratio is retained separately as a player-level indicator.')
    para('Aggregate tables report arithmetic mean and sample standard deviation across successful repetitions. Incomplete matrices are identified in completion.json. Failed attempts remain available for inspection.')
    page('Measured comparison')
    path = session / 'analysis' / 'aggregate_metrics.csv'
    if path.exists():
        with path.open(newline='') as handle:
            rows = list(csv.DictReader(handle))
        data = [['Profile / ABR', 'N', 'Startup s', 'Stall %', 'Bitrate kbps', 'Switches']]
        for row in rows:
            def metric(name):
                try:
                    return f'{float(row[name + "_mean"]):.2f} +/- {float(row[name + "_std"]):.2f}'
                except (ValueError, KeyError):
                    return 'unavailable'
            data.append([row['profile'] + ' / ' + row['abr_strategy'], row['runs'],
                metric('startup_delay_s'), metric('rebuffer_ratio_pct'), metric('average_bitrate_kbps'), metric('quality_switches')])
        table(data, [105, 25, 90, 90, 90, 90])
        para('Values show mean +/- sample standard deviation. A single run cannot estimate sample spread.')
    else:
        para('No completed measured runs are available in this session. Run the experiment matrix to populate this page.')
    para('Read analysis/run_metrics.csv for every successful attempt and aggregate_metrics.csv for the full metric table, including utilization and QoE. Use the measured rows to explain which strategy trades quality for fewer stalls under each condition.')
    chart = session / 'analysis' / 'bitrate_comparison.png'
    if chart.exists():
        story.append(Image(str(chart), width=400, height=230))
    page('Trace evidence and interpretation')
    para('Open captures/session.pcapng in Wireshark. Filter tcp.flags.syn == 1 to inspect TCP establishment, http.request to inspect the MPD and segment GETs on port 8080, and tcp.analysis.retransmission to inspect recovery. The client address should be 10.0.1.10 and the origin 10.0.3.10.')
    para('For the automated HTTP/2 matrix, set Wireshark TLS key-log filename to tls-keys.log from this session, then filter http2. Confirm HTTP/2 negotiation using the Nginx access log proto and h2 fields. A live manually opened browser needs its own TLS key log for decryption.')
    para('Required annotated Wireshark screenshots must identify frame numbers, addresses, ports, TCP flags, and the MPD/segment requests or decrypted HTTP/2 fields. See docs/EVALUATION.txt for the screenshot checklist. Packet files and player screenshots are saved automatically, while packet annotations require review in Wireshark.')
    para('Compare bitrate-vs-capacity curves with buffer levels and stall intervals. A drop in capacity can initially be masked by buffered video. High selected bitrate during a low-capacity interval can therefore occur while the buffer drains. TCP payload utilization and selected bitrate describe different measurements.')
    page('Reproducibility, limitations and AI disclosure')
    para('Run Start-Windows.cmd on Windows with Ubuntu WSL 2, or bash Start-Linux.sh on Ubuntu 22.04/24.04. First setup installs dependencies and encodes media. Mode 1 opens a live lab, mode 2 runs the HTTP/1.1 matrix, and mode 3 runs the HTTP/2 matrix. Internet is required for first setup. Keep the machine awake and close unrelated network-heavy workloads.')
    para('The local bridge, browser implementation, encoder behavior and shared laptop CPU can influence results. The source is 720p and the 1080p ladder level is upscaled. Profile transition times include a small initial acknowledgement delay before the playback timer. Complete runs and packet evidence must be reviewed before claiming a strategy is superior.')
    para('AI-use disclosure draft for team review: OpenAI Codex assisted with source review, routing fixes, launch scripts, telemetry and experiment orchestration, metric analysis, documentation and test design. The students must review the implementation, perform the live experiments, verify packet evidence and measured conclusions, and describe their own contributions accurately under the course policy.')
    para('References: CS3001 Fall 2026 project brief, common requirements on pages 1-2 and Project 25 on page 23; submitted project proposal; dash.js ABR documentation at https://dashif.org/dash.js/pages/usage/abr/settings.html; Microsoft WSL networking documentation at https://learn.microsoft.com/windows/wsl/networking; Nginx HTTP/2 module documentation at https://nginx.org/en/docs/http/ngx_http_v2_module.html.')

    def footer(canvas, doc):
        canvas.setFont('Helvetica', 9)
        canvas.drawString(42, 25, f'CS3001 Project 25 | {session.name}')
        canvas.drawRightString(A4[0] - 42, 25, str(doc.page))

    SimpleDocTemplate(str(session / 'Technical-Report.pdf'), pagesize=A4,
                      leftMargin=42, rightMargin=42, topMargin=40, bottomMargin=45).build(
                          story, onFirstPage=footer, onLaterPages=footer)


if __name__ == '__main__':
    build(sys.argv[1])
