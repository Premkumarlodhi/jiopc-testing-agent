#website.py
import time
import os
import psutil
from playwright.sync_api import sync_playwright


class WebsiteChecker:
    def __init__(self):
        self.bot_signatures = [
            "captcha", "recaptcha", "g-recaptcha", "cf-turnstile",
            "cloudflare", "checking your browser", "verify you are human"
        ]
        self.args = ["--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage"]
        # Change 1: instance slots for the shared browser and playwright context
        self._pw = None
        self.browser = None

    def get_agent_memory(self):
        """Returns the VmRSS of ONLY the Python Orchestrator, excluding the browser."""
        return psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)

    def start(self):
        """
        Change 1: Launch the shared Playwright context and Chromium instance once
        for the entire Part A run. Call this in execute_part_a before the test loop.
        """
        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.launch(headless=True, args=self.args)

    def stop(self):
        """
        Change 1: Tear down the shared browser and Playwright context.
        Call this in execute_part_a in a finally block after the test loop so it
        always runs even if an individual evaluate() call raises.
        """
        if self.browser:
            self.browser.close()
            self.browser = None
        if self._pw:
            self._pw.stop()
            self._pw = None

    def evaluate(self, test_case):
        url = test_case['url']
        expected_elements = test_case.get('elements', [])
        max_latency_ms = test_case.get('load_time_max_ms', 5000)
        # Change 7: field was defined in the YAML but never read — now it is
        expected_bot_detection = test_case.get('expected_bot_detection', False)

        print(f"  -> [METRIC] Agent VmRSS (Pre-Nav): {self.get_agent_memory():.1f} MB")

        # Change 1: per-URL isolation via a fresh context+page only; the browser
        # itself is shared across all evaluate() calls via self.browser
        # Change 3: initialize start_time and latency_ms before the try block so
        # the except path always has them and never has to hardcode 0
        context = None
        page = None
        start_time = time.perf_counter()
        latency_ms = 0

        try:
            context = self.browser.new_context()
            page = context.new_page()

            # Block heavy assets to keep latency measurements accurate
            page.route("**/*", lambda route: route.abort()
                       if route.request.resource_type in ["image", "media", "font"]
                       else route.continue_())

            # Change 2: domcontentloaded replaces networkidle.
            # Streaming platforms (Jio Cinema) and SPAs with WebSocket/polling
            # connections never reach networkidle — they time out at 15s and
            # the except branch was returning 0ms (now fixed by Change 3).
            # The element wait_for() calls below are the real readiness gate.
            response = page.goto(url, wait_until="domcontentloaded", timeout=15000)
            latency_ms = int((time.perf_counter() - start_time) * 1000)

            if response is None:
                return "FAIL", latency_ms, "No network response received."
            
            if response.status == 403:
                if expected_bot_detection:
                    return "BLOCKED", latency_ms, "Server returned 403 — expected IP/bot block for this endpoint."
                return "BLOCKED", latency_ms, "Server returned 403 — server-level bot/IP block detected."
            
            if response.status >= 400:
                return "FAIL", latency_ms, f"HTTP Error Status {response.status}."

            # Change 4: bot-signature scan runs BEFORE the latency threshold check.
            # Previously, a slow bot-challenge page (e.g. Cloudflare JS challenge
            # taking 6s on a 5s threshold) was short-circuited as a latency FAIL,
            # hiding the real root cause. Correct order: classify first, gate second.
            html_content = page.content().lower()
            for signature in self.bot_signatures:
                if signature in html_content:
                    # Change 7: BLOCKED on an expected site vs. an unexpected site
                    # are now distinguishable in the log and the LLM's anomaly feed
                    if expected_bot_detection:
                        return "BLOCKED", latency_ms, (
                            f"Anti-bot screen detected ({signature})"
                            f" — expected outcome for this test case."
                        )
                    return "BLOCKED", latency_ms, (
                        f"Unexpected anti-bot screen intercepted ({signature})."
                    )

            if latency_ms > max_latency_ms:
                return "FAIL", latency_ms, (
                    f"Latency ({latency_ms}ms) exceeded threshold ({max_latency_ms}ms)."
                )

            missing_elements = []
            for item in expected_elements:
                # Safely extract the string whether it's a dict or a raw string
                selector_str = item.get('selector') if isinstance(item, dict) else item
                try:
                    page.locator(selector_str).first.wait_for(state="visible", timeout=5000)
                except Exception:
                    missing_elements.append(selector_str)

            if missing_elements:
                return "FAIL", latency_ms, (
                    f"Missing target UI elements: {', '.join(missing_elements)}"
                )

            return "PASS", latency_ms, "Reachability, timing, and DOM structure verified."

        except Exception as e:
            # Change 3: actual elapsed time instead of the original hardcoded 0.
            # A 15-second navigation timeout was previously reported as 0ms.
            latency_ms = int((time.perf_counter() - start_time) * 1000)
            return "FAIL", latency_ms, f"Execution crash: {str(e)}"

        finally:
            # Change 1: close only this URL's context and page; the shared browser
            # stays alive for the next evaluate() call
            if page:
                page.close()
            if context:
                context.close()
