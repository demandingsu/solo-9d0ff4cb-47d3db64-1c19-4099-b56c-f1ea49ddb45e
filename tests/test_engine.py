"""引擎层关键功能自测：校验、翻面镜像、重叠余厚、双搭配与全局选优。"""

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import engine  # noqa: E402
from app.demo import DEMO_BOARD  # noqa: E402


def make_board(**over):
    board = {
        "id": 1, "name": "t", "width_mm": 1000, "height_mm": 800,
        "thickness_mm": 28,
        "strips": [
            {"id": 1, "seq": 1, "face": "front", "label": "F1", "holes": [
                {"id": 10, "seq": 1, "x_mm": 200, "y_mm": 200, "diameter_mm": 8,
                 "actual_depth_mm": None},
                {"id": 11, "seq": 2, "x_mm": 900, "y_mm": 200, "diameter_mm": 8,
                 "actual_depth_mm": None},
            ]},
            {"id": 2, "seq": 2, "face": "back", "label": "B1", "holes": [
                {"id": 20, "seq": 1, "x_mm": 1000, "y_mm": 200, "diameter_mm": 8,
                 "actual_depth_mm": None},
                {"id": 21, "seq": 2, "x_mm": 300, "y_mm": 200, "diameter_mm": 8,
                 "actual_depth_mm": None},
            ]},
        ],
    }
    board.update(over)
    return board


class ValidationTests(unittest.TestCase):
    def test_demo_payload_valid(self):
        self.assertEqual(engine.validate_board_payload(DEMO_BOARD), [])

    def test_dimensions_must_be_positive(self):
        errors = engine.validate_board_payload(
            {"width_mm": 0, "height_mm": 800, "thickness_mm": -1, "strips": []})
        self.assertTrue(any("宽" in e for e in errors))
        self.assertTrue(any("厚" in e for e in errors))

    def test_hole_must_remain_inside_board(self):
        payload = {
            "width_mm": 100, "height_mm": 100, "thickness_mm": 20,
            "strips": [{"face": "front", "holes": [
                {"x_mm": 5, "y_mm": 50, "diameter_mm": 20},   # r=10 -> 左缘 -5
                {"x_mm": 50, "y_mm": 50, "diameter_mm": 4},
            ]}],
        }
        errors = engine.validate_board_payload(payload)
        self.assertTrue(any("超出板左缘" in e for e in errors), errors)

    def test_same_face_overlap_rejected(self):
        payload = {
            "width_mm": 500, "height_mm": 500, "thickness_mm": 20,
            "strips": [
                {"face": "front", "holes": [
                    {"x_mm": 100, "y_mm": 100, "diameter_mm": 20},
                    {"x_mm": 120, "y_mm": 100, "diameter_mm": 20}]},  # 两孔相切，允许
                {"face": "front", "holes": [
                    {"x_mm": 110, "y_mm": 100, "diameter_mm": 20},  # 与前两孔均重叠
                    {"x_mm": 400, "y_mm": 400, "diameter_mm": 6}]},
            ],
        }
        errors = engine.validate_board_payload(payload)
        self.assertTrue(any("同面" in e and "重叠" in e for e in errors), errors)

    def test_tangent_allowed(self):
        payload = {
            "width_mm": 500, "height_mm": 500, "thickness_mm": 20,
            "strips": [{"face": "front", "holes": [
                {"x_mm": 100, "y_mm": 100, "diameter_mm": 20},  # r10
                {"x_mm": 130, "y_mm": 100, "diameter_mm": 20}]},  # 距30 = r和 -> 相切
            ],
        }
        self.assertEqual(engine.validate_board_payload(payload), [])

    def test_max_16_strips_and_exactly_two_holes(self):
        strips = [{"face": "front", "holes": [
            {"x_mm": 10 + i * 30, "y_mm": 100, "diameter_mm": 4},
            {"x_mm": 10 + i * 30, "y_mm": 300, "diameter_mm": 4}]}
            for i in range(17)]
        errors = engine.validate_board_payload(
            {"width_mm": 2000, "height_mm": 1000, "thickness_mm": 20, "strips": strips})
        self.assertTrue(any("最多 16" in e for e in errors))

        bad = {"width_mm": 500, "height_mm": 500, "thickness_mm": 20,
               "strips": [{"face": "front", "holes": [
                   {"x_mm": 100, "y_mm": 100, "diameter_mm": 6}]}]}
        errors = engine.validate_board_payload(bad)
        self.assertTrue(any("恰好有 2" in e for e in errors))


class FlipAndOverlapTests(unittest.TestCase):
    def test_back_coordinate_mirrors_along_vertical_edge(self):
        board = make_board()
        holes = engine.flatten_holes(board)
        by_key = {h["key"]: h for h in holes}
        # 背面孔 id=20：录入 x=1000（背视左缘起）-> 正面投影 x = 1000-1000 = 0? W=1000
        px, py = engine.projected_xy(by_key["h20"], 1000)
        self.assertAlmostEqual(px, 0.0)
        self.assertAlmostEqual(py, 200.0)
        # id=21 录入 x=300 -> 投影 700，与正面 id=11 (x=900?) 等下：本测试板 W=1000
        px2, _ = engine.projected_xy(by_key["h21"], 1000)
        self.assertAlmostEqual(px2, 700.0)

    def test_demo_flip_aligns_overlap_pairs(self):
        board = DEMO_BOARD
        holes = engine.flatten_holes(board)
        pairs = engine.find_overlaps(holes, board["width_mm"])
        labels = sorted(p["label"] for p in pairs)
        # 4 组：挂条1<->挂条2 两组完全重合；挂条3孔1<->挂条4孔1 部分重叠
        self.assertEqual(len(pairs), 3, labels)
        self.assertTrue(any("挂条1" in l and "挂条2" in l for l in labels))
        self.assertTrue(any("挂条3" in l and "挂条4" in l for l in labels))

    def test_overlap_residual_uses_sum_of_two_depths(self):
        board = make_board()  # W=1000: 正 h10@200 与背 h21 投影@700? 不对齐；用 DEMO 对齐结构
        demo = DEMO_BOARD
        combos = engine.build_combos(demo)
        choice = {str(sc["strip_id"]): 0 for sc in combos}
        rep = engine.evaluate_selection(demo, combos, choice)
        # 对齐重合对：d=8 -> 标准深 max(10,12)=12；T=28 -> 重叠余厚 28-12-12=4
        overlap_points = [p for p in rep["points"] if p["kind"] == "overlap"]
        self.assertTrue(any(abs(p["residual_mm"] - 4.0) < 1e-6 for p in overlap_points))
        self.assertAlmostEqual(rep["min_residual_mm"], 4.0, places=6)
        self.assertTrue(rep["feasible"])


class SelectionTests(unittest.TestCase):
    def test_demo_plan_has_two_combos_per_strip_and_picks_best(self):
        result = engine.plan_board(DEMO_BOARD)
        self.assertTrue(result["feasible"], result["message"])
        self.assertEqual(len(result["combos"]), 4)
        for sc in result["combos"]:
            self.assertEqual(len(sc["combos"]), 2)
            self.assertEqual([c["index"] for c in sc["combos"]], [0, 1])
            for c in sc["combos"]:
                self.assertEqual(len(c["depths"]), 2)
        # 枚举空间 2^4=16
        self.assertEqual(result["total_assignments"], 16)
        # 候选 A 每孔不深于 B；最优必为全 A
        self.assertEqual(result["choice"], {str(sc["strip_id"]): 0 for sc in result["combos"]})
        self.assertAlmostEqual(result["report"]["min_residual_mm"], 4.0)

    def test_selector_enumerates_and_rejects_nonpositive_assignment(self):
        # 手工构造会“交叉”的双搭配，验证枚举选优确实在全局尺度上取舍
        board = {
            "width_mm": 100, "height_mm": 100, "thickness_mm": 20,
            "strips": [
                {"id": 1, "seq": 1, "face": "front", "label": "S1", "holes": [
                    {"id": 1, "seq": 1, "x_mm": 50, "y_mm": 50, "diameter_mm": 10},
                    {"id": 2, "seq": 2, "x_mm": 10, "y_mm": 10, "diameter_mm": 2}]},
                {"id": 2, "seq": 2, "face": "back", "label": "S2", "holes": [
                    {"id": 3, "seq": 1, "x_mm": 50, "y_mm": 50, "diameter_mm": 10},   # 投影(50,50) 与 h1 重合
                    {"id": 4, "seq": 2, "x_mm": 10, "y_mm": 10, "diameter_mm": 2}]},  # 投影(90,10) 不重叠
            ],
        }
        combos = [
            {"strip_id": 1, "combos": [
                {"index": 0, "depths": {"h1": 4, "h2": 16}},
                {"index": 1, "depths": {"h1": 16, "h2": 4}},
            ]},
            {"strip_id": 2, "combos": [
                {"index": 0, "depths": {"h3": 4, "h4": 4}},
                {"index": 1, "depths": {"h3": 4, "h4": 4}},
            ]},
        ]
        sel = engine.select_best(board, combos)
        self.assertTrue(sel["feasible"], sel["diagnostics"])
        self.assertEqual(sel["best_choice"], {"1": 0, "2": 0})
        # 最优最薄 = h2 孔底 20-16=4（重叠区 20-4-4=12）
        self.assertAlmostEqual(sel["best_report"]["min_residual_mm"], 4.0)
        # 选 S1=B 时重叠余厚 20-16-4=0，必须被判为不可行
        bad = engine.evaluate_selection(board, combos, {"1": 1, "2": 0})
        self.assertFalse(bad["feasible"])
        self.assertAlmostEqual(bad["min_residual_mm"], 0.0)

    def test_infeasible_when_shallowest_depths_sum_too_deep(self):
        board = {
            "width_mm": 200, "height_mm": 200, "thickness_mm": 10,
            "strips": [
                {"id": 1, "seq": 1, "face": "front", "label": "F", "holes": [
                    {"id": 1, "seq": 1, "x_mm": 100, "y_mm": 100, "diameter_mm": 8},
                    {"id": 2, "seq": 2, "x_mm": 40, "y_mm": 40, "diameter_mm": 6}]},
                {"id": 2, "seq": 2, "face": "back", "label": "B", "holes": [
                    {"id": 3, "seq": 1, "x_mm": 100, "y_mm": 100, "diameter_mm": 8},
                    {"id": 4, "seq": 2, "x_mm": 160, "y_mm": 40, "diameter_mm": 6}]},
            ],
        }
        result = engine.plan_board(board)
        self.assertFalse(result["feasible"])
        self.assertTrue(result["diagnostics"])

    def test_actual_depth_is_hard_lower_bound_for_replan(self):
        board = engine__demo_with_actual(hole_id=1, depth=20.0)
        result = engine.plan_board(board)
        # 挂条1孔1 实测 20，与其背面重合孔标准深 12 相加 32 > T28 -> 无解
        self.assertFalse(result["feasible"])
        # 搭配深度不得浅于实测
        for sc in result["combos"]:
            for c in sc["combos"]:
                for info in sc["holes"]:
                    if info["hole_id"] == 1:
                        self.assertGreaterEqual(c["depths"][info["key"]], 20.0 - 1e-9)


def engine__demo_with_actual(hole_id, depth):
    import copy
    board = copy.deepcopy(DEMO_BOARD)
    board["id"] = 1
    # 给 strip/hole 补 id 以匹配引擎 key 规则
    sid = 0
    for s in board["strips"]:
        sid += 1
        s["id"] = sid
        for hi, h in enumerate(s["holes"], start=1):
            h["id"] = (sid - 1) * 2 + hi
            h["seq"] = hi
            if h["id"] == hole_id:
                h["actual_depth_mm"] = depth
    return board


if __name__ == "__main__":
    unittest.main(verbosity=2)
