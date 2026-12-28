"""A path containing blanks must remain a single compiler argument."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/xcross-proj"))
from xcconfig import BuildSettingsResolver, entries_from_pbx_dict, parse_xcconfig_file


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

    def test_string_inherits_array_across_layers(self):
        resolver = BuildSettingsResolver([
            entries_from_pbx_dict({
                "PROJECT_DIR": "C:/My Projects/App",
                "MY_INCS": ["$(PROJECT_DIR)/a", "$(PROJECT_DIR)/b"],
            }),
            entries_from_pbx_dict({"MY_INCS": '$(inherited) "$(PROJECT_DIR)/c"'}),
            entries_from_pbx_dict({"MY_INCS": "${inherited} d", "HEADER_SEARCH_PATHS": "$(MY_INCS)"}),
        ], {})
        self.assertEqual(resolver.as_list("HEADER_SEARCH_PATHS"),
                         ["C:/My Projects/App/a", "C:/My Projects/App/b", "C:/My Projects/App/c", "d"])

    def test_xcconfig_path_list_and_alias_do_not_require_a_paths_suffix(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "project.xcconfig"
            path.write_text(
                'VENDOR = "D:/External Headers"\n'
                'INCS = $(VENDOR) $(VENDOR)/Include "$(PROJECT_DIR)/My Headers" $(PROJECT_DIR)/Public\n'
                'OTHER = First Second\n'
                'ALIAS = ${INCS} $(OTHER)\n'
                'USER_HEADER_SEARCH_PATHS = $(ALIAS)\n',
                encoding="utf-8",
            )
            resolver = BuildSettingsResolver([
                entries_from_pbx_dict({"PROJECT_DIR": "C:/Src Folder"}), parse_xcconfig_file(path),
            ], {})
        self.assertEqual(resolver.as_list("USER_HEADER_SEARCH_PATHS"), [
            "D:/External Headers", "D:/External Headers/Include", "C:/Src Folder/My Headers",
            "C:/Src Folder/Public", "First", "Second",
        ])

    def test_inherited_absolute_array_stays_a_list_when_appending_relative_paths(self):
        resolver = BuildSettingsResolver([
            entries_from_pbx_dict({"DIRS": ["D:/SDK"]}),
            entries_from_pbx_dict({"DIRS": "$(inherited) Relative"}),
            entries_from_pbx_dict({"DIRS": "${inherited} Extra", "HEADER_SEARCH_PATHS": "$(DIRS)"}),
        ], {})
        self.assertEqual(resolver.as_list("HEADER_SEARCH_PATHS"), ["D:/SDK", "Relative", "Extra"])

    def test_quoted_reference_is_a_single_path_even_when_the_same_alias_is_also_bare(self):
        resolver = BuildSettingsResolver([entries_from_pbx_dict({
            "VENDOR": "Third Party/Headers",
            "HEADER_SEARCH_PATHS": """  "$(VENDOR)"  $(VENDOR)    '${VENDOR}'  """,
        })], {})
        self.assertEqual(resolver.as_list("HEADER_SEARCH_PATHS"),
                         ["Third Party/Headers", "Third", "Party/Headers", "Third Party/Headers"])

    def test_quoted_relative_reference_with_nested_root_and_suffix(self):
        resolver = BuildSettingsResolver([entries_from_pbx_dict({
            "PROJECT_DIR": "D:/My App", "VENDOR": "$(PROJECT_DIR)/Third Party/Headers",
            "SINGLE": "'External Headers'", "DOUBLE": '"Extra Includes"',
            "HEADER_SEARCH_PATHS": """'$(VENDOR)' "${VENDOR}" "$(VENDOR)/Sub Folder" "$(SINGLE)" '${DOUBLE}'""",
        })], {})
        self.assertEqual(resolver.as_list("HEADER_SEARCH_PATHS"), [
            "D:/My App/Third Party/Headers", "D:/My App/Third Party/Headers",
            "D:/My App/Third Party/Headers/Sub Folder", "External Headers", "Extra Includes",
        ])

    def test_quoted_nested_reference_keeps_internal_spaces_and_drops_root_quotes(self):
        resolver = BuildSettingsResolver([entries_from_pbx_dict({
            "ROOT": '"D:/Workspace Root"', "DIR": "$(ROOT)/Third  Party/Headers",
            "ALIASED": "$(DIR)", "HEADER_SEARCH_PATHS": '''"$(ALIASED)" "$(DIR)"/Includes''',
        })], {})
        self.assertEqual(resolver.as_list("HEADER_SEARCH_PATHS"), [
            "D:/Workspace Root/Third  Party/Headers", "D:/Workspace Root/Third  Party/Headers/Includes",
        ])

    def test_indirect_cycles_are_detected(self):
        resolver = BuildSettingsResolver([entries_from_pbx_dict({
            "HEADER_SEARCH_PATHS": "$(LIBS)", "LIBS": "$(MORE)", "MORE": "$(LIBS)",
        })], {})
        with self.assertRaisesRegex(ValueError, "Recursive"):
            resolver.as_list("HEADER_SEARCH_PATHS")

    def test_unquoted_roots_and_scalar_replacement_are_not_split(self):
        resolver = BuildSettingsResolver([
            entries_from_pbx_dict({"CUSTOM": ["A", "B"]}),
            entries_from_pbx_dict({
                "PROJECT_DIR": "D:/My Projects/App", "CUSTOM": "E:/Game Engine/Lib",
                "OTHER": "D:/One F:/Two", "ALIAS": "$(CUSTOM)",
                "LIBRARY_SEARCH_PATHS": "$(PROJECT_DIR) $(ALIAS) $(OTHER)",
            }),
        ], {})
        self.assertEqual(resolver.as_list("LIBRARY_SEARCH_PATHS"),
                         ["D:/My Projects/App", "E:/Game Engine/Lib", "D:/One", "F:/Two"])

    def test_self_reference_does_not_recurse_indefinitely(self):
        resolver = BuildSettingsResolver([entries_from_pbx_dict({
            "USER_HEADER_SEARCH_PATHS": "$(USER_HEADER_SEARCH_PATHS)",
        })], {})
        with self.assertRaisesRegex(ValueError, "Recursive"):
            resolver.as_list("USER_HEADER_SEARCH_PATHS")
