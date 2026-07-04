#health.py
import os
import signal  # Change 1: required for killpg calls in Changes 3 and 4
import time
import shlex
import shutil
import subprocess
from pathlib import Path
import psutil
from xdg.DesktopEntry import DesktopEntry
from xdg.Exceptions import ParsingError


class HealthChecker:
    def __init__(self):
        self.system_path = Path("/usr/share/applications/")
        self.local_path = Path.home() / ".local/share/applications/"
        self.poll_overhead_ms = self._calibrate_poll_overhead()

    @staticmethod
    def _process_name_matches(actual_name, expected_name):
        """
        Linux truncates /proc/<pid>/stat's comm field (what psutil.name() reads)
        to 15 characters. Exact equality silently fails to match any expected
        process name of 16+ chars. Compare against the shorter of the two,
        truncated, so both directions are covered.
        """
        if actual_name == expected_name:
            return True
        return actual_name == expected_name[:15]
        
    def _calibrate_poll_overhead(self, iterations=5):
        """
        Measures the average CPU cost of one psutil poll iteration, excluding
        the 0.5s sleep, by mirroring the exact calls made in
        launch_and_monitor's loop body. Called once at init.
        Result is subtracted from reported launch latencies in evaluate().
        """
        self_proc = psutil.Process(os.getpid())
        current_uid = os.getuid()
        samples = []
        for _ in range(iterations):
            t0 = time.perf_counter()
            # Mirror fast path
            try:
                self_proc.name()
                for child in self_proc.children(recursive=True):
                    try:
                        child.name()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
            # Mirror heuristic fallback
            for proc in psutil.process_iter(['pid', 'name', 'uids', 'create_time']):
                try:
                    _ = (
                        proc.info['uids'].real == current_uid and
                        proc.info['name'] and
                        proc.info['create_time']
                    )
                except (psutil.NoSuchProcess, psutil.AccessDenied, KeyError):
                    pass
            samples.append((time.perf_counter() - t0) * 1000)
        return round(sum(samples) / len(samples), 2)
        
    def _resolve_desktop_path(self, desktop_file_target):
        """Resolves the .desktop file path across system and local directories."""
        target_path = Path(desktop_file_target)

        # If the YAML provides an absolute path, check it directly
        if target_path.is_absolute() and target_path.exists():
            return target_path

        # Otherwise, check system directory first, then local user directory
        sys_target = self.system_path / target_path.name
        if sys_target.exists():
            return sys_target

        loc_target = self.local_path / target_path.name
        if loc_target.exists():
            return loc_target

        return None

    def verify_executable(self, desktop_file_target):
        """
        Phase 2: Static Verification
        Reads the .desktop file, extracts the Exec= line, and verifies the binary exists.

        Change 2: Three sub-changes applied here.
          2a — Strip Freedesktop field-code placeholders (%f, %F, %u, %U, %i, %c, %k)
               before any further processing; they have no file/URI arg to fill in this context.
          2b — Flatpak special case: shutil.which('flatpak') only confirms the launcher
               binary exists, not the specific app. Detect the Flatpak case and verify
               the actual app-id is registered via `flatpak info`.
          2c — Return exec_tokens (list) instead of binary_path (string) so the full
               cleaned command reaches Popen in launch_and_monitor.

        Returns: (bool is_valid, list|None exec_tokens, str detail_message)
        """
        resolved_path = self._resolve_desktop_path(desktop_file_target)
        if not resolved_path:
            return False, None, "Desktop file missing in system and local paths."

        try:
            # Parse strictly adhering to Freedesktop standards
            entry = DesktopEntry(str(resolved_path))
            exec_cmd = entry.getExec()
            if not exec_cmd:
                return False, None, "Desktop file malformed: Missing Exec key."
        except ParsingError:
            return False, None, "Failed to parse Desktop file due to syntax error."

        # Tokenize the command string. shlex properly handles quoted strings.
        tokens = shlex.split(exec_cmd)
        if not tokens:
            return False, None, "Exec key is empty."

        # Change 2a: Strip Freedesktop field-code placeholders.
        # These are substitution markers for a file/URI argument that is not present here.
        # Without stripping, they appear as literal tokens in the argv passed to Popen.
        FIELD_CODES = {'%f', '%F', '%u', '%U', '%i', '%c', '%k'}
        tokens = [t for t in tokens if t not in FIELD_CODES]
        if not tokens:
            return False, None, "Exec key is empty after stripping field codes."

        # Change 2b: Flatpak special case.
        # Resolve the binary first; if it is the flatpak launcher, a generic
        # shutil.which / os.access check would pass for every app regardless of whether
        # that specific app is actually installed — it only confirms flatpak itself exists.
        binary_path = shutil.which(tokens[0])
        if binary_path and os.path.basename(binary_path) == 'flatpak':
            # Extract the app-id: the first non-flag dotted token after 'run'
            app_id = None
            found_run = False
            for tok in tokens[1:]:
                if tok == 'run':
                    found_run = True
                elif found_run and not tok.startswith('-') and '.' in tok:
                    app_id = tok
                    break
            if not app_id:
                return False, None, "Flatpak Exec= has no identifiable app-id after 'run'."
            result = subprocess.run(
                ['flatpak', 'info', app_id],
                capture_output=True, timeout=5
            )
            if result.returncode != 0:
                return False, None, f"Flatpak app '{app_id}' is not registered/installed."
            # Change 2c (Flatpak path): return the full token list, not binary_path
            return True, tokens, f"Flatpak static verification passed for '{app_id}'."

        # Change 2c (non-Flatpak path): return full token list instead of bare binary_path.
        # launch_and_monitor needs the complete argument list, not just tokens[0].
        if not binary_path:
            return False, None, f"Binary '{tokens[0]}' not found in system PATH."
        if not os.access(binary_path, os.X_OK):
            return False, None, f"Binary '{binary_path}' exists but lacks execute permissions."
        return True, tokens, "Static verification passed."

    def launch_and_monitor(self, exec_tokens, expected_process_name, timeout_s):
        # Capture strict temporal baseline
        spawn_time = time.time() 
        
        try:
            process = subprocess.Popen(
                exec_tokens,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True 
            )
        except Exception as e:
            return "FAIL", None, 0, f"Failed to spawn process: {str(e)}", None, spawn_time

        target_pid = None
        loop_start = time.perf_counter()

        while (time.perf_counter() - loop_start) < timeout_s:
            # 1. Fast Path: Check immediate process tree
            try:
                spawned = psutil.Process(process.pid)
                if self._process_name_matches(spawned.name(), expected_process_name):
                    target_pid = process.pid
                else:
                    for child in spawned.children(recursive=True):
                        if self._process_name_matches(child.name(), expected_process_name):
                            target_pid = child.pid
                            break
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass 

            # 2. Heuristic Fallback: Safely catch double-forked daemons
            # Filters by UID (current_uid was computed but unused before) and
            # create_time >= spawn_time so we never match a pre-existing process
            # with the same name that was already running before this test case.
            if not target_pid:
                current_uid = os.getuid()
                for proc in psutil.process_iter(['pid', 'name', 'uids', 'create_time']):
                    try:
                        if not (proc.info['uids'].real == current_uid and
                                proc.info['create_time'] >= (spawn_time - 0.5)):
                            continue
                        spawned = psutil.Process(proc.pid)
                        if self._process_name_matches(spawned.name(), expected_process_name):
                            target_pid = proc.pid
                        else:
                            for child in spawned.children(recursive=True):
                                if self._process_name_matches(child.name(), expected_process_name):
                                    target_pid = child.pid
                                    break
                    except (psutil.NoSuchProcess, psutil.AccessDenied, KeyError):
                        pass
            if target_pid:
                break

            time.sleep(0.5)

        latency_ms = int((time.perf_counter() - loop_start) * 1000)

        if not target_pid:
            # Cleanup process group if we fail to find the specific app
            try:
                pgid = os.getpgid(process.pid)
                os.killpg(pgid, signal.SIGTERM)
                time.sleep(1)
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except (ProcessLookupError, OSError):
                    pass
            except (ProcessLookupError, OSError):
                pass
            return "FAIL", None, latency_ms, f"Process '{expected_process_name}' did not appear.", None, spawn_time

        return "PASS", target_pid, latency_ms, "Process successfully launched.", process, spawn_time

    def capture_telemetry_and_kill(self, target_pid, popen_pid, expected_process_name, spawn_time):
        final_status = "PASS"
        telemetry_detail = None

        try:
            proc = psutil.Process(target_pid)
            proc.cpu_percent(interval=None)
        except psutil.NoSuchProcess:
            final_status = "DEGRADED"
            telemetry_detail = f"Process PID {target_pid} terminated unexpectedly."
        else:
            time.sleep(5)
            try:
                mem_info = proc.memory_info()
                ram_mb = mem_info.rss / (1024 * 1024)
                cpu_usage = proc.cpu_percent(interval=None)
                telemetry_detail = f"Healthy at T+5s. CPU: {cpu_usage:.1f}%, RAM: {ram_mb:.1f} MB."
            except psutil.NoSuchProcess:
                final_status = "DEGRADED"
                telemetry_detail = f"Process PID {target_pid} crashed during T+5s wait."
        finally:
            # 1. Standard Cleanup: Hit the known process group
            try:
                pgid = os.getpgid(popen_pid)
                os.killpg(pgid, signal.SIGTERM)
                time.sleep(3)
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except (ProcessLookupError, OSError):
                    pass
            except (ProcessLookupError, OSError):
                pass
            
            # 2. Surgical Orphan Sweep: Only kill processes mapped to our exact temporal fingerprint
            current_uid = os.getuid()
            for proc in psutil.process_iter(['pid', 'name', 'uids', 'create_time']):
                try:
                    if (proc.info['uids'].real == current_uid and 
                        proc.info['name'] == expected_process_name and 
                        proc.info['create_time'] >= (spawn_time - 0.1)):
                        proc.kill()
                except (psutil.NoSuchProcess, psutil.AccessDenied, KeyError):
                    pass

        return final_status, telemetry_detail

    def evaluate(self, test_case):
        """
        Executes the Part B logic and returns standard hackathon result codes.

        Change 5: Four sub-changes applied here.
          5a — verify_executable unpacking: binary_path → exec_tokens
          5b — launch_and_monitor call: executable_path=binary_path → exec_tokens=exec_tokens
          5c — capture_telemetry_and_kill call: pass popen_obj.pid as second argument
          5d — finally block removed entirely. capture_telemetry_and_kill now owns all
               cleanup unconditionally via its own finally. The popen_obj = None
               initializer that existed solely to make the old finally safe is also gone.

        Returns: (status, duration_ms, detail_message)
        """
        app_name = test_case['name']
        desktop_file = test_case['desktop_file']
        process_name = test_case['process_name']
        timeout = test_case['launch_timeout_s']

        start_time = time.perf_counter()
        agent_mem = psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
        print(f"Agent Footprint: {agent_mem:.1f} MB")

        # --- PHASE 2: STATIC VERIFICATION ---
        # Change 5a: unpack exec_tokens (list), not binary_path (str)
        is_valid, exec_tokens, phase2_detail = self.verify_executable(desktop_file)
        if not is_valid:
            duration_ms = int((time.perf_counter() - start_time) * 1000)
            return "FAIL", duration_ms, f"Pre-check failed: {phase2_detail}"

        # --- PHASE 3: LAUNCH & MONITOR ---
        # Change 5b: pass exec_tokens list so the full command reaches Popen
        status, target_pid, latency_ms, phase3_detail, popen_obj, spawn_time = self.launch_and_monitor(
            exec_tokens=exec_tokens,
            expected_process_name=process_name,
            timeout_s=timeout
        )
        if status == "FAIL":
            duration_ms = int((time.perf_counter() - start_time) * 1000)
            return "FAIL", duration_ms, f"Launch failed: {phase3_detail}"

        # --- PHASE 4: TELEMETRY & CLEANUP ---
        # Change 5c: pass popen_obj.pid so capture_telemetry_and_kill can issue killpg
        # Change 5d: no try/finally here — capture_telemetry_and_kill owns cleanup
        #            unconditionally via its internal finally block
        final_status, telemetry_detail = self.capture_telemetry_and_kill(target_pid, popen_obj.pid, process_name, spawn_time)
        duration_ms = int((time.perf_counter() - start_time) * 1000)
        corrected_latency_ms = max(0, latency_ms - round(self.poll_overhead_ms))
        if latency_ms == 0:
            latency_note = (
                "Launch latency: <15ms (sub-poll-resolution; "
                "process appeared before first 500ms poll cycle)."
            )
        else:
            latency_note = (
                f"Launch latency: {latency_ms}ms "
                f"(corrected: {corrected_latency_ms}ms, "
                f"poll overhead subtracted: {self.poll_overhead_ms:.1f}ms)."
            )
        combined_detail = f"{latency_note} {telemetry_detail}"

        return final_status, duration_ms, combined_detail


# Execution block for testing
if __name__ == "__main__":
    checker = HealthChecker()

    # Simulating the exact data structure expected from the YAML config
    dummy_case = {
        'name': 'QTerminal',
        'desktop_file': '/usr/share/applications/qterminal.desktop',
        'process_name': 'qterminal',
        'launch_timeout_s': 10
    }

    print("Testing Phase 2 Static Verification...")
    result, duration, detail = checker.evaluate(dummy_case)
    print(f"Result: {result}")
    print(f"Duration: {duration}ms")
    print(f"Detail: {detail}")
