#presence.py
import os
import time
import re
from xdg.DesktopEntry import DesktopEntry
from xdg.Exceptions import ParsingError

class PresenceChecker:
    def __init__(self):
        self.app_dirs = [
            "/usr/share/applications/",
            os.path.expanduser("~/.local/share/applications/")
        ]
        self.desktop_base = os.path.expanduser("~/Desktop/")

    def _normalize(self, text):
        """Reduces any string to its raw lowercase alphanumeric root."""
        return re.sub(r'[^a-z0-9]', '', str(text).lower())

    def find_app_metadata(self, expected_name):
        """Scans application directories using normalized string matching."""
        target_root = self._normalize(expected_name)
        
        for directory in self.app_dirs:
            if not os.path.exists(directory):
                continue
            
            for filename in os.listdir(directory):
                if not filename.endswith(".desktop"):
                    continue
                
                filepath = os.path.join(directory, filename)
                
                # 1. Check if normalized target is in normalized filename
                if target_root in self._normalize(filename):
                    try:
                        return filepath, DesktopEntry(filepath).getCategories()
                    except ParsingError:
                        pass
                
                # 2. Check internal Name= AND GenericName= properties as fallback
                try:
                    entry = DesktopEntry(filepath)
                    file_name = self._normalize(entry.getName())
                    file_generic = self._normalize(entry.getGenericName())
                    
                    if target_root in file_name or target_root in file_generic:
                        return filepath, entry.getCategories()
                except ParsingError:
                    pass
                    
        return None, []

    def check_desktop_shortcut(self, expected_name, expected_folder):
        """Verifies shortcut existence via normalized matching."""
        target_dir = os.path.join(self.desktop_base, expected_folder)
        if not os.path.exists(target_dir):
            return False
        
        target_root = self._normalize(expected_name)
        
        for filename in os.listdir(target_dir):
            if not filename.endswith(".desktop"):
                continue
            
            # 1. Match filename
            if target_root in self._normalize(filename):
                return True
                
            # 2. Match internal Name= or GenericName=
            filepath = os.path.join(target_dir, filename)
            try:
                entry = DesktopEntry(filepath)
                file_name = self._normalize(entry.getName())
                file_generic = self._normalize(entry.getGenericName())
                
                if target_root in file_name or target_root in file_generic:
                    return True
            except ParsingError:
                pass
                
        return False

    def evaluate(self, test_case):
        app_name = test_case['name']
        expected_category = test_case['start_menu_category']
        expected_folder = test_case['desktop_folder']

        # Use monotonic clock instead of system clock
        start_time = time.perf_counter()

        filepath, categories = self.find_app_metadata(app_name)
        
        if not filepath:
            duration_ms = int((time.perf_counter() - start_time) * 1000)
            return "MISSING", duration_ms, f"Could not find .desktop file for {app_name}."

        # Freedesktop categories are returned as a list. We check if our expected category 
        # is a normalized substring of any listed category.
        norm_expected_cat = self._normalize(expected_category)
        category_match = any(norm_expected_cat in self._normalize(cat) for cat in categories)
        
        desktop_match = self.check_desktop_shortcut(app_name, expected_folder)

        duration_ms = int((time.perf_counter() - start_time) * 1000)

        if category_match and desktop_match:
            return "PASS", duration_ms, "Correctly categorised and present on desktop."
        
        errors = []
        if not category_match:
            # Join actual categories for better LLM diagnostic context
            actual_cats = ", ".join(categories) if categories else "None"
            errors.append(f"Expected category '{expected_category}' not found in [{actual_cats}]")
        if not desktop_match:
            errors.append(f"Missing from desktop folder '{expected_folder}'")
        
        return "MISPLACED", duration_ms, "; ".join(errors)
