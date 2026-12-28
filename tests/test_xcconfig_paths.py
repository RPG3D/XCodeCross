"""A path containing blanks must remain a single compiler argument."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/xcross-proj"))
from xcconfig import BuildSettingsResolver, entries_from_pbx_dict


class SearchPaths(unittest.TestCase):
    def test_expand_project_root_after_tokenization(self):
        resolver = BuildSettingsResolver([
            entries_from_pbx_dict({
                "PROJECT_DIR": "D:/中文 Workspace/App",
                "HEADERS": "$(PROJECT_DIR)/Headers",
                "HEADER_SEARCH_PATHS": ["$(PROJECT_DIR)/Core", "$(HEADERS)/My Includes"],
            }),
            entries_from_pbx_dict({"HEADER_SEARCH_PATHS": '$(inherited) "F:/Library Files" E:/Headers'}),
        ], {})
        self.assertEqual(resolver.as_list("HEADER_SEARCH_PATHS"), [
            "D:/中文 Workspace/App/Core", "D:/中文 Workspace/App/Headers/My Includes",
            "F:/Library Files", "E:/Headers",
        ])

    def test_windows_separators_and_escaped_spaces(self):
        resolver = BuildSettingsResolver([entries_from_pbx_dict({
            "LIBRARY_SEARCH_PATHS": r'D:\SDK\Lib "$(ROOT)/Lib Files" $(ROOT)/Lib\ Files',
            "ROOT": "F:/Other Disk",
        })], {})
        self.assertEqual(resolver.as_list("LIBRARY_SEARCH_PATHS"),
                         ["D:/SDK/Lib", "F:/Other Disk/Lib Files", "F:/Other Disk/Lib Files"])

    def test_non_path_lists_keep_variable_expansion(self):
        resolver = BuildSettingsResolver([entries_from_pbx_dict({
            "ARCHS_STANDARD": "arm64 x86_64", "ARCHS": "$(ARCHS_STANDARD)",
            "FLAGS": "-Wall -g", "OTHER_CFLAGS": "$(FLAGS) -O2",
        })], {})
        self.assertEqual(resolver.as_list("ARCHS"), ["arm64", "x86_64"])
        self.assertEqual(resolver.as_list("OTHER_CFLAGS"), ["-Wall", "-g", "-O2"])

    def test_path_arrays_stay_lists_when_referenced(self):
        resolver = BuildSettingsResolver([entries_from_pbx_dict({
            "PROJECT_DIR": "D:/A B", "BASE": ["$(PROJECT_DIR)/Lib", "E:/Extra Headers"],
            "BASE_PATHS": "$(BASE) Common", "HEADER_SEARCH_PATHS": "$(BASE_PATHS) Third",
        })], {})
        self.assertEqual(resolver.as_list("HEADER_SEARCH_PATHS"),
                         ["D:/A B/Lib", "E:/Extra Headers", "Common", "Third"])

    def test_self_reference_does_not_recurse_indefinitely(self):
        resolver = BuildSettingsResolver([entries_from_pbx_dict({
            "USER_HEADER_SEARCH_PATHS": "$(USER_HEADER_SEARCH_PATHS)",
        })], {})
        with self.assertRaisesRegex(ValueError, "Recursive"):
            resolver.as_list("USER_HEADER_SEARCH_PATHS")
