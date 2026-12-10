import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "compare.py"
EXAMPLE = ROOT / "examples" / "packet.json"
spec = importlib.util.spec_from_file_location("bid_excerpt_compare", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class TestCompare(unittest.TestCase):
    def setUp(self):
        self.packet = json.loads(EXAMPLE.read_text(encoding="utf-8"))

    def first(self):
        return module.compare(self.packet)["pairs"][0]

    def test_sample_pair_only_and_versioned_locations(self):
        report = module.compare(self.packet)
        self.assertEqual(len(report["pairs"]), 1)
        pair = report["pairs"][0]
        self.assertEqual(pair["pair"], ["A", "B"])
        self.assertEqual(pair["readable_unit_pairs_compared"], 4)
        self.assertEqual(pair["versions"], ["A-06", "B-02"])
        self.assertEqual(pair["stages"], ["工作稿", "工作稿"])
        self.assertEqual(len(pair["candidates"]), 2)
        hits = {c["basis_status"]: c for c in pair["candidates"]}
        found = hits["found_in_declared_common_source"]
        self.assertEqual(found["basis_locations"][0]["loc"], "附件一/交付表/第1行")
        self.assertIn(" ", found["right"]["quote"])
        self.assertEqual(found["right"]["end_char"], len(found["right"]["quote"]))
        unlocated = hits["whole_span_unlocated_in_read_common_source_units"]
        self.assertEqual(unlocated["basis_locations"], [])
        self.assertEqual([x["id"] for x in pair["basis_used"]], ["T"])
        self.assertEqual(pair["gaps"][0]["loc"], "附图/塔北/左下角")

    def test_competing_scope_guards(self):
        for field, value, status in [
            ("subject", "甲设计组", "blocked_same_subject"),
            ("subject", " 甲设计组 ", "blocked_same_subject"),
            ("subject", None, "blocked_unknown_project_lot_or_subject"),
            ("subject", "待确认", "blocked_unknown_project_lot_or_subject"),
            ("lot", None, "blocked_unknown_project_lot_or_subject"),
            ("lot", "测风二标段", "blocked_different_project_or_lot"),
            ("project", "其他项目", "blocked_different_project_or_lot"),
        ]:
            with self.subTest(field=field, value=value):
                packet = copy.deepcopy(self.packet)
                packet["documents"][1][field] = value
                pair = module.compare(packet)["pairs"][0]
                self.assertEqual(pair["status"], status)
                self.assertEqual(pair["readable_unit_pairs_compared"], 0)
                self.assertFalse(pair["candidates"])

    def test_unsupported_and_unreadable_baselines(self):
        self.packet["baselines"][0]["units"] = [
            {"loc": "表1", "text": None, "reason": "只有缩略图"}]
        pair = self.first()
        self.assertEqual({x["basis_status"] for x in pair["candidates"]},
                         {"common_source_unreadable"})
        self.assertEqual({x["document"] for x in pair["gaps"]}, {"A", "T"})
        del self.packet["baselines"]
        self.assertEqual({x["basis_status"] for x in self.first()["candidates"]},
                         {"no_declared_common_source_for_pair"})

    def test_nonoverlapping_brackets_and_unicode_offsets(self):
        self.packet["min_chars"] = 3
        a = "丁🍃 A B C；东侧风向。"
        b = "戊🍃ABC：东侧风向。"
        self.packet["documents"][0]["units"] = [{"loc": "甲第1段", "text": a}]
        self.packet["documents"][1]["units"] = [{"loc": "乙第2段", "text": b}]
        for item in self.first()["candidates"]:
            for side, raw in (("left", a), ("right", b)):
                cite = item[side]
                self.assertEqual(cite["quote"], raw[cite["start_char"]-1:cite["end_char"]])
        self.assertEqual([c["left"]["quote"] for c in self.first()["candidates"]],
                         ["🍃 A B C", "东侧风向。"])

    def test_revised_common_source_changes_classification(self):
        self.packet["baselines"][1]["common_to"].append("B")
        # The bidder text shares one extra punctuation mark outside the common source.
        revised = self.first()["candidates"][1]
        self.assertEqual(revised["basis_status"], "partial_common_source_overlap")
        part = revised["partial_basis_locations"][0]
        self.assertEqual(part["basis"]["document"], "X")
        self.assertEqual(part["left"]["quote"], part["basis"]["quote"])
        self.assertEqual(revised["left"]["quote"], "：" + part["basis"]["quote"])
        self.packet["baselines"][1]["units"][0]["text"] = "：" + self.packet["baselines"][1]["units"][0]["text"]
        first = self.first()
        self.assertEqual({x["basis_status"] for x in first["candidates"]},
                         {"found_in_declared_common_source"})

    def test_all_unreadable_not_zero_clearance(self):
        self.packet["documents"][0]["units"] = [self.packet["documents"][0]["units"][-1]]
        pair = self.first()
        self.assertEqual(pair["status"], "no_readable_unit_pair")
        self.assertEqual(pair["readable_unit_pairs_compared"], 0)
        self.assertTrue(pair["gaps"])

    def test_input_validation(self):
        for field, value in [("pairs", []), ("pairs", [["A", "A"]]),
                             ("pairs", [["A", "B"], ["B", "A"]]),
                             ("pairs", [["A", "X"]]), ("min_chars", True),
                             ("min_chars", 0), ("scope", "")]:
            with self.subTest(field=field, value=value):
                packet = copy.deepcopy(self.packet)
                packet[field] = value
                with self.assertRaises(module.PacketError):
                    module.compare(packet)
        self.packet["documents"][0].pop("version")
        with self.assertRaises(module.PacketError):
            module.compare(self.packet)

    def test_cli_output_and_preserve_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.json"
            command = [sys.executable, str(SCRIPT), str(EXAMPLE), "-o", str(path)]
            subprocess.run(command, check=True, capture_output=True)
            self.assertEqual(json.loads(path.read_bytes())["pairs"][0]["pair"], ["A", "B"])
            before = path.read_bytes()
            attempt = subprocess.run(command, capture_output=True)
            self.assertEqual(attempt.returncode, 2)
            self.assertEqual(path.read_bytes(), before)

    def test_duplicate_json_field(self):
        with self.assertRaises(module.PacketError):
            json.loads('{"scope":"A","scope":"B"}', object_pairs_hook=module.unique_key)


if __name__ == "__main__":
    unittest.main()

