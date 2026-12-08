"""Run the full 45-run matrix in fresh Chrome contexts over the routed bridge."""
import argparse
import json
from pathlib import Path
from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='http://localhost:8080/')
    parser.add_argument('--session', required=True)
    args = parser.parse_args()
    session = Path(args.session)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chrome', headless=True,
            args=['--no-sandbox', '--autoplay-policy=no-user-gesture-required',
                  f'--ssl-key-log-file={session / "tls-keys.log"}'])
        try:
            for profile in ['A', 'B', 'C']:
                for strategy in ['throughput', 'bola', 'dynamic']:
                    for number in range(1, 6):
                        print(f'Running {profile} / {strategy} / {number} of 5', flush=True)
                        with browser.new_context(ignore_https_errors=True, viewport={'width': 1280, 'height': 900}) as context:
                            page = context.new_page()
                            page.goto(args.url)
                            page.locator('#videoPlayer').evaluate('(v) => v.muted = true')
                            page.select_option('#profile', profile)
                            page.select_option('#abrStrategy', strategy)
                            page.fill('#runNumber', str(number))
                            page.click('#startButton')
                            page.wait_for_function('window.labRunResult !== undefined', timeout=900_000)
                            result = page.evaluate('window.labRunResult')
                            page.screenshot(path=str(session / 'evidence' / (result['runId'] + '.png')))
                            if not result['completed'] or result['telemetryFailures']:
                                raise RuntimeError(f'Run failed validation: {result}')
                            print(json.dumps(result), flush=True)
        finally:
            browser.close()


if __name__ == '__main__':
    main()
