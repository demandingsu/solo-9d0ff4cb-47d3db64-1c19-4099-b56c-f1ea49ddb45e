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


def single_strip_board(thickness, diameter=8, actuals=(None, None)):
    return {
        "width_mm": 1200, "height_mm": 800, "thickness_mm": thickness,
        "strips": [{
            "id": 1, "seq": 1, "face": "front", "label": "S1",
            "holes": [
                {"id": 1, "seq": 1, "x_mm": 200, "y_mm": 200,
                 "diameter_mm": diameter, "actual_depth_mm": actuals[0]},
                {"id": 2, "seq": 2, "x_mm": 900, "y_mm": 200,
                 "diameter_mm": diameter, "actual_depth_mm": actuals[1]},
            ],
        }],
    }


class StepScaleTests(unittest.TestCase):
    """按 0.5 mm 刻度排表的规则：A 向上、B 向下，边界逐档核对。"""

    def test_ceil_and_floor_helpers(self):
        self.assertEqual(engine.ceil_to_step(12.0), 12.0)
        self.assertEqual(engine.ceil_to_step(12.1), 12.5)
        self.assertEqual(engine.ceil_to_step(12.499), 12.5)
        self.assertEqual(engine.ceil_to_step(12.9), 13.0)
        self.assertEqual(engine.floor_to_step(13.9), 13.5)
        self.assertEqual(engine.floor_to_step(14.0), 14.0)
        # 十进制浮点误差不能把恰在刻度上的值推过界
        self.assertEqual(engine.ceil_to_step(12.5), 12.5)
        self.assertEqual(engine.ceil_to_step(0.1 + 0.2), 0.5)

    def test_actual_12_1_gives_A_12_5_not_12(self):
        board = engine__demo_with_actual(hole_id=1, depth=12.1)
        combos = engine.build_combos(board)
        h1 = next(h for h in combos[0]["holes"] if h["key"] == "h1")
        self.assertEqual(h1["depth_floor_mm"], 12.1)
        self.assertEqual(h1["std_depth_mm"], 12.5)   # 绝不能是 12.0
        result = engine.plan_board(board)
        # 全 A 选组下该孔限深 12.5；重排不得浅于实测
        self.assertGreaterEqual(result["report"]["depths"]["h1"] - 1e-9, 12.1)
        self.assertAlmostEqual(result["report"]["min_residual_mm"], 3.5, places=6)

    def test_A_takes_shallowest_step_above_floor(self):
        for actual, expect in [(12.1, 12.5), (12.4, 12.5), (12.5, 12.5), (12.6, 13.0)]:
            board = single_strip_board(28, actuals=(actual, None))
            combos = engine.build_combos(board)
            self.assertEqual(combos[0]["holes"][0]["std_depth_mm"], expect, actual)

    def test_B_takes_deepest_compliant_step_within_target_and_web(self):
        # T=14：原目标 18，但留 1 mm 只能到 13 → B=13.0，A=12.0
        sc = engine.build_combos(single_strip_board(14))[0]
        self.assertEqual(sc["holes"][0]["deep_target_mm"], 18.0)
        self.assertEqual(sc["combos"][1]["depths"]["h1"], 13.0)
        self.assertEqual(sc["combos"][0]["depths"]["h1"], 12.0)
        self.assertTrue(sc["combos"][1]["available"])
        # 孔底余厚恰为 1.0 mm
        self.assertAlmostEqual(14 - sc["holes"][0]["deep_depth_mm"], 1.0)

        # T=13：目标 18，限深上限 12 → B=12.0，与 A 同深（仍可用）
        sc2 = engine.build_combos(single_strip_board(13))[0]
        self.assertEqual(sc2["combos"][1]["depths"]["h1"], 12.0)
        self.assertTrue(sc2["combos"][1]["available"])

        # T=13.5：上限 12.5 → B 落在 12.5（向下刻度）
        sc3 = engine.build_combos(single_strip_board(13.5))[0]
        self.assertEqual(sc3["combos"][1]["depths"]["h1"], 12.5)

    def test_B_target_step_wins_when_shallower_than_web_limit(self):
        # 实测 12.1 → 原目标 18.1、留底上限 27；B 取 18.0（不超过目标）
        sc = engine.build_combos(single_strip_board(28, actuals=(12.1, 12.0)))[0]
        self.assertEqual(sc["holes"][0]["std_depth_mm"], 12.5)
        self.assertEqual(sc["holes"][0]["deep_depth_mm"], 18.0)
        self.assertLessEqual(sc["holes"][0]["deep_depth_mm"],
                             sc["holes"][0]["deep_target_mm"])

    def test_B_unavailable_below_threshold_and_whole_strip_blocked(self):
        # T=12.5 时留底上限 11.5 < 下限 12：任一孔无合规 B → 整根挂条 B 不可用
        sc = engine.build_combos(single_strip_board(12.5))[0]
        self.assertFalse(sc["combos"][1]["available"])
        self.assertEqual(sc["combos"][1]["depths"], {})
        self.assertIn("搭配 B 不可用", sc["combos"][1]["unavailable_reason"])
        # A 档仍按原规则生成
        self.assertEqual(sc["combos"][0]["depths"]["h1"], 12.0)
        self.assertTrue(sc["combos"][0]["available"])

        # 一根可用、一根不可用：不可用的那根整组 B 关闭
        board = single_strip_board(28)
        board["strips"].append({
            "id": 2, "seq": 2, "face": "back", "label": "S2",
            "holes": [
                {"id": 3, "seq": 1, "x_mm": 1000, "y_mm": 400, "diameter_mm": 8},
                {"id": 4, "seq": 2, "x_mm": 300, "y_mm": 400, "diameter_mm": 8},
            ],
        })
        blocked = engine.unavailable_b_strips(engine.build_combos(
            dict(board, thickness_mm=12.5)))
        self.assertEqual(len(blocked), 2)  # 薄板对两根都成立

    def test_selector_never_picks_unavailable_B(self):
        board = single_strip_board(12.5)
        result = engine.plan_board(board)
        # A 单孔余厚 0.5 仍为正 → 可行，且只能选 A
        self.assertTrue(result["feasible"], result["message"])
        self.assertEqual(result["choice"], {"1": 0})
        # 强制 B 的手动评估判不可行，并在报告中标注
        rep = engine.evaluate_selection(board, result["combos"], {"1": 1})
        self.assertFalse(rep["feasible"])
        self.assertTrue(rep["invalid_choices"])

    def test_plan_message_lists_unavailable_b(self):
        result = engine.plan_board(single_strip_board(12.5))
        self.assertTrue(result["unavailable_b_strips"])
        self.assertIn("搭配 B 不可用", result["message"])

    def test_legacy_compliance_check(self):
        board = single_strip_board(28, actuals=(12.1, None))
        fresh = engine.plan_board(board)
        ok_plan = {"combos": fresh["combos"], "choice": fresh["choice"]}
        chk = engine.check_plan_compliance(board, ok_plan)
        self.assertTrue(chk["compliant"], chk["violations"])

        # 旧规则产物：A=12（浅于实测 12.1）、B 超过原加深目标 18.1
        import copy
        bad = copy.deepcopy(ok_plan)
        bad["combos"][0]["combos"][0]["depths"]["h1"] = 12.0
        bad["combos"][0]["combos"][1]["depths"]["h1"] = 18.5
        chk2 = engine.check_plan_compliance(board, bad)
        self.assertTrue(chk2["needs_replan"])
        text = "；".join(chk2["violations"])
        self.assertIn("浅于下界 12.1", text)
        self.assertIn("超过原加深目标 18.1", text)

        # 留底不足：T=14 旧表 B=14.0 只剩 0 板厚
        thin = single_strip_board(14)
        bad2 = {"combos": engine.build_combos(thin), "choice": {"1": 1}}
        bad2["combos"][0]["combos"][1]["depths"]["h1"] = 14.0
        chk3 = engine.check_plan_compliance(thin, bad2)
        self.assertIn("板厚", "；".join(chk3["violations"]))

        # B 不可用时旧表仍列出 B → 违规
        bad3 = {"combos": engine.build_combos(single_strip_board(12.5)),
                "choice": {"1": 1}}
        chk4 = engine.check_plan_compliance(single_strip_board(12.5), bad3)
        self.assertTrue(chk4["needs_replan"])
        self.assertIn("B 档不可用", "；".join(chk4["violations"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
