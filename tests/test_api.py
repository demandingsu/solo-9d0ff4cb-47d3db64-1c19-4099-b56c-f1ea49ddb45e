"""HTTP / 持久化 / 实测回填工作流自测（Flask test client + 临时 SQLite）。"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import db  # noqa: E402
from app.demo import DEMO_BOARD  # noqa: E402
from app.server import create_app  # noqa: E402


class ApiCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test.db")
        self._old_db_path = db.DB_PATH
        db.DB_PATH = self.db_path
        db.init_db(self.db_path)
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self):
        db.DB_PATH = self._old_db_path
        self.tmp.cleanup()

    def post_json(self, path, payload):
        return self.client.post(path, data=json.dumps(payload),
                                content_type="application/json")

    def test_health_and_index(self):
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("限深工作台".encode("utf-8"), page.data)

    def test_create_demo_board_and_plan(self):
        r = self.post_json("/api/demo/boards", {})
        self.assertEqual(r.status_code, 201, r.data)
        data = r.get_json()
        self.assertTrue(data["feasible"])
        board = data["board"]
        self.assertEqual(len(board["strips"]), 4)
        self.assertEqual(sum(len(s["holes"]) for s in board["strips"]), 8)
        plan = data["plan"]
        self.assertEqual(plan["status"], "active")
        self.assertEqual(len(plan["combos"]), 4)
        self.assertAlmostEqual(plan["min_residual_mm"], 4.0, places=6)
        # 列表接口可见
        lst = self.client.get("/api/boards").get_json()["boards"]
        self.assertEqual(len(lst), 1)
        self.assertEqual(lst[0]["latest_plan_status"], "active")

    def test_validation_errors_return_400(self):
        bad = {
            "name": "坏板", "width_mm": 100, "height_mm": 100, "thickness_mm": 20,
            "strips": [{"face": "front", "holes": [
                {"x_mm": 10, "y_mm": 50, "diameter_mm": 40},   # 孔半径20 -> 出界
                {"x_mm": 50, "y_mm": 50, "diameter_mm": 6}]}],
        }
        r = self.post_json("/api/boards", bad)
        self.assertEqual(r.status_code, 400)
        self.assertTrue(r.get_json()["errors"])

        too_many = dict(DEMO_BOARD)
        too_many["strips"] = [
            {"face": "front", "holes": [
                {"x_mm": 20 + i * 40, "y_mm": 100, "diameter_mm": 4},
                {"x_mm": 20 + i * 40, "y_mm": 300, "diameter_mm": 4}]}
            for i in range(17)]
        r = self.post_json("/api/boards", too_many)
        self.assertEqual(r.status_code, 400)
        self.assertTrue(any("16" in e for e in r.get_json()["errors"]))

    def test_actual_backfill_monotonic_and_old_plan_retired(self):
        created = self.post_json("/api/demo/boards", {}).get_json()
        bid = created["board"]["id"]
        first_hole = created["board"]["strips"][0]["holes"][0]
        hid = first_hole["id"]

        # 首次回填 12mm
        r = self.post_json(f"/api/holes/{hid}/actual", {"depth_mm": 12})
        self.assertEqual(r.status_code, 200, r.data)
        data = r.get_json()
        self.assertTrue(data["actual_saved"])
        self.assertTrue(data["feasible"])
        board = data["board"]
        hole = next(h for s in board["strips"] for h in s["holes"] if h["id"] == hid)
        self.assertEqual(hole["actual_depth_mm"], 12.0)
        # 版本历史：最新 v2 active(actual_replan)，v1 已停用
        statuses = [(p["version"], p["status"], p["source"], p["retired_reason"])
                    for p in board["plans"]]
        self.assertIn((2, "active", "actual_replan", ""), statuses)
        self.assertIn((1, "retired", "demo", "actual_updated"), statuses)

        # 回退到更浅深度 -> 409，原值保留
        r2 = self.post_json(f"/api/holes/{hid}/actual", {"depth_mm": 10})
        self.assertEqual(r2.status_code, 409)
        self.assertEqual(r2.get_json()["code"], "ACTUAL_NOT_DEEPER")
        detail = self.client.get(f"/api/boards/{bid}").get_json()["board"]
        hole2 = next(h for s in detail["strips"] for h in s["holes"] if h["id"] == hid)
        self.assertEqual(hole2["actual_depth_mm"], 12.0)

        # 同值重复回填允许（幂等记录）
        r3 = self.post_json(f"/api/holes/{hid}/actual", {"depth_mm": 12})
        self.assertEqual(r3.status_code, 200, r3.data)

        # 非法深度
        r4 = self.post_json(f"/api/holes/{hid}/actual", {"depth_mm": -3})
        self.assertEqual(r4.status_code, 400)

    def test_actual_that_makes_plan_infeasible_still_saved(self):
        created = self.post_json("/api/demo/boards", {}).get_json()
        bid = created["board"]["id"]
        hid = created["board"]["strips"][0]["holes"][0]["id"]  # 与背面孔重合的 d8 孔
        r = self.post_json(f"/api/holes/{hid}/actual", {"depth_mm": 20})
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertFalse(data["feasible"])
        self.assertTrue(data["actual_saved"])
        self.assertIn("排不出", data["message"])

        detail = self.client.get(f"/api/boards/{bid}").get_json()["board"]
        hole = next(h for s in detail["strips"] for h in s["holes"] if h["id"] == hid)
        self.assertEqual(hole["actual_depth_mm"], 20.0)  # 实测照存
        self.assertEqual(detail["plan"]["status"], "infeasible")
        # 旧的演示方案已停用
        self.assertTrue(any(p["status"] == "retired" for p in detail["plans"]))
        # 无解原因可经单版本接口读取
        pid = detail["plan"]["id"]
        pr = self.client.get(f"/api/plans/{pid}").get_json()["plan"]
        self.assertFalse(pr["report"])
        self.assertTrue(pr["diagnostics"])

    def test_evaluate_manual_choice_changes_residual(self):
        created = self.post_json("/api/demo/boards", {}).get_json()
        bid = created["board"]["id"]
        combos = created["plan"]["combos"]
        choices_a = {str(sc["strip_id"]): 0 for sc in combos}
        r = self.post_json(f"/api/boards/{bid}/evaluate", {"choices": choices_a})
        self.assertEqual(r.status_code, 200, r.data)
        rep_a = r.get_json()["report"]
        self.assertAlmostEqual(rep_a["min_residual_mm"], 4.0)

        choices_b = dict(choices_a)
        choices_b[str(combos[0]["strip_id"])] = 1  # 挂条1 改加深
        r2 = self.post_json(f"/api/boards/{bid}/evaluate", {"choices": choices_b})
        rep_b = r2.get_json()["report"]
        # 挂条1 两孔 12 -> 18；与挂条2 重合对 18+12=30 > T28 -> 非正
        self.assertFalse(rep_b["feasible"])
        self.assertLess(rep_b["min_residual_mm"], rep_a["min_residual_mm"])

    def test_regenerate_and_add_and_delete_strip(self):
        created = self.post_json("/api/demo/boards", {}).get_json()
        bid = created["board"]["id"]
        r = self.client.post(f"/api/boards/{bid}/plans")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["feasible"])

        new_strip = {"face": "front", "label": "新增挂条", "holes": [
            {"x_mm": 600, "y_mm": 120, "diameter_mm": 5},
            {"x_mm": 600, "y_mm": 700, "diameter_mm": 5}]}
        r2 = self.post_json(f"/api/boards/{bid}/strips", new_strip)
        self.assertEqual(r2.status_code, 201, r2.data)
        detail = r2.get_json()["board"]
        self.assertEqual(len(detail["strips"]), 5)

        sid = detail["strips"][-1]["id"]
        r3 = self.client.delete(f"/api/strips/{sid}")
        self.assertEqual(r3.status_code, 200)
        detail2 = self.client.get(f"/api/boards/{bid}").get_json()["board"]
        self.assertEqual(len(detail2["strips"]), 4)

        r4 = self.client.delete(f"/api/boards/{bid}")
        self.assertEqual(r4.status_code, 200)
        self.assertEqual(self.client.get(f"/api/boards/{bid}").status_code, 404)

    def test_persistence_across_app_instances(self):
        tmp = tempfile.TemporaryDirectory()
        path = os.path.join(tmp.name, "persist.db")
        old = db.DB_PATH
        db.DB_PATH = path
        try:
            db.init_db(path)
            app1 = create_app()
            c1 = app1.test_client()
            r = c1.post("/api/demo/boards", data=json.dumps({}),
                        content_type="application/json")
            self.assertEqual(r.status_code, 201)
            bid = r.get_json()["board"]["id"]

            # 模拟容器重启：新应用实例、同一数据库文件
            app2 = create_app()
            c2 = app2.test_client()
            lst = c2.get("/api/boards").get_json()["boards"]
            self.assertTrue(any(b["id"] == bid for b in lst))
            detail = c2.get(f"/api/boards/{bid}").get_json()["board"]
            self.assertEqual(len(detail["strips"]), 4)
            self.assertIsNotNone(detail["plan"])
        finally:
            db.DB_PATH = old
            tmp.cleanup()


class StepScaleWorkflowTests(unittest.TestCase):
    """0.5 mm 刻度、B 档不可用与旧表停用的 HTTP 工作流。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test.db")
        self._old_db_path = db.DB_PATH
        db.DB_PATH = self.db_path
        db.init_db(self.db_path)
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self):
        db.DB_PATH = self._old_db_path
        self.tmp.cleanup()

    def post_json(self, path, payload):
        return self.client.post(path, data=json.dumps(payload),
                                content_type="application/json")

    THIN_BOARD = {
        "name": "薄板 12.5mm", "width_mm": 600, "height_mm": 400,
        "thickness_mm": 12.5,
        "strips": [{"face": "front", "label": "薄板挂条", "holes": [
            {"x_mm": 150, "y_mm": 100, "diameter_mm": 8},
            {"x_mm": 450, "y_mm": 100, "diameter_mm": 8}]}],
    }

    def test_backfill_12_1_uses_12_5_step_over_http(self):
        created = self.post_json("/api/demo/boards", {}).get_json()
        bid = created["board"]["id"]
        hid = created["board"]["strips"][0]["holes"][0]["id"]
        r = self.post_json(f"/api/holes/{hid}/actual", {"depth_mm": 12.1})
        self.assertEqual(r.status_code, 200, r.data)
        plan = r.get_json()["plan"]
        info = next(h for h in plan["combos"][0]["holes"] if h["hole_id"] == hid)
        self.assertEqual(info["depth_floor_mm"], 12.1)
        self.assertEqual(info["std_depth_mm"], 12.5)  # 不再给出 12.0
        self.assertGreaterEqual(plan["report"]["depths"][info["key"]], 12.1)
        # 历史：v1 停用，v2 生效，实测与流水可查
        self.assertEqual(plan["status"], "active")
        self.assertEqual(plan["version"], 2)
        board = r.get_json()["board"]
        self.assertIn((1, "retired", "actual_updated"),
                      [(p["version"], p["status"], p["retired_reason"])
                       for p in board["plans"]])
        audit = board["depth_audits"][0]
        self.assertAlmostEqual(audit["depth_mm"], 12.1)

    def test_thin_board_keeps_A_but_blocks_B(self):
        r = self.post_json("/api/boards", self.THIN_BOARD)
        self.assertEqual(r.status_code, 201, r.data)
        data = r.get_json()
        self.assertTrue(data["feasible"], data["message"])
        combos = data["plan"]["combos"]
        b = next(c for c in combos[0]["combos"] if c["index"] == 1)
        self.assertFalse(b["available"])
        self.assertEqual(b["depths"], {})
        self.assertIn("搭配 B 不可用", b["unavailable_reason"])
        self.assertEqual(data["plan"]["choice"], {"%d" % combos[0]["strip_id"]: 0})
        # 手动预览选 B 被拒（409 B_UNAVAILABLE）
        sid = combos[0]["strip_id"]
        r2 = self.post_json(f"/api/boards/{data['board']['id']}/evaluate",
                            {"choices": {str(sid): 1}})
        self.assertEqual(r2.status_code, 409)
        self.assertEqual(r2.get_json()["code"], "B_UNAVAILABLE")
        # 选 A 仍可正常预览
        r3 = self.post_json(f"/api/boards/{data['board']['id']}/evaluate",
                            {"choices": {str(sid): 0}})
        self.assertEqual(r3.status_code, 200)
        self.assertTrue(r3.get_json()["report"]["feasible"])

    def test_legacy_violating_active_plan_is_retired_on_open(self):
        created = self.post_json("/api/demo/boards", {}).get_json()
        bid = created["board"]["id"]
        hid = created["board"]["strips"][0]["holes"][0]["id"]
        # 先按新规则回填 12.1（v2 active，A=12.5）
        self.post_json(f"/api/holes/{hid}/actual", {"depth_mm": 12.1})

        # 用直连 SQL 把在用表改造成旧规则产物：A 回落到 12.0
        conn = db.connect(self.db_path)
        row = conn.execute(
            "SELECT * FROM plan WHERE board_id = ? AND status = 'active' ORDER BY version DESC",
            (bid,)).fetchone()
        combos = json.loads(row["combos_json"])
        key = "h%d" % hid
        combos[0]["combos"][0]["depths"][key] = 12.0
        conn.execute("UPDATE plan SET combos_json = ? WHERE id = ?",
                     (json.dumps(combos, ensure_ascii=False), row["id"]))
        conn.commit()
        conn.close()

        detail = self.client.get(f"/api/boards/{bid}").get_json()["board"]
        chk = detail["rule_check"]
        self.assertTrue(chk["checked"])
        self.assertTrue(chk["needs_replan"])
        self.assertIn("浅于下界 12.1", "；".join(chk["violations"]))
        self.assertEqual(detail["plan"]["status"], "retired")
        self.assertEqual(detail["plan"]["retired_reason"], "rule_violation")
        # 违规明细随旧表快照保留，实测与新规则限深可查
        stale = self.client.get(f"/api/plans/{detail['plan']['id']}").get_json()["plan"]
        self.assertTrue(stale["meta"]["rule_violations"])
        actual = next(h for s in detail["strips"] for h in s["holes"] if h["id"] == hid)
        self.assertAlmostEqual(actual["actual_depth_mm"], 12.1)
        self.assertTrue(detail["depth_audits"])

        # 再次打开仍是停用状态（不会重复写入版本）
        detail2 = self.client.get(f"/api/boards/{bid}").get_json()["board"]
        self.assertEqual(detail2["plan"]["status"], "retired")
        self.assertEqual(detail2["plan"]["version"], 2)

        # 点「重新排方案」后产生合规新表，旧表历史保留
        r = self.client.post(f"/api/boards/{bid}/plans")
        self.assertEqual(r.status_code, 200, r.data)
        body = r.get_json()
        self.assertTrue(body["feasible"])
        plan = body["plan"]
        self.assertEqual(plan["status"], "active")
        info = next(h for h in plan["combos"][0]["holes"] if h["hole_id"] == hid)
        self.assertEqual(info["std_depth_mm"], 12.5)
        versions = [(p["version"], p["status"]) for p in body["board"]["plans"]]
        self.assertIn((2, "retired"), versions)
        self.assertIn((3, "active"), versions)

        # 合规表再次打开不再触发停用
        detail3 = self.client.get(f"/api/boards/{bid}").get_json()["board"]
        self.assertFalse(detail3["rule_check"]["needs_replan"])
        self.assertEqual(detail3["plan"]["status"], "active")

    def test_compliant_plan_is_kept_on_open(self):
        created = self.post_json("/api/demo/boards", {}).get_json()
        bid = created["board"]["id"]
        before = created["plan"]
        detail = self.client.get(f"/api/boards/{bid}").get_json()["board"]
        self.assertTrue(detail["rule_check"]["checked"])
        self.assertTrue(detail["rule_check"]["compliant"])
        self.assertEqual(detail["plan"]["status"], "active")
        self.assertEqual(detail["plan"]["version"], before["version"])

    def test_b_unavailable_after_thickness_change(self):
        # 从 28 mm 改成 12.5 mm：旧表停用并重排。
        # Ø8 孔下限 12 > 留底上限 11.5 → 对应两挂条 B 不可用；
        # Ø6 孔下限 10，B 取 11.5 仍合规；重合大孔使整板排不出。
        created = self.post_json("/api/demo/boards", {}).get_json()
        bid = created["board"]["id"]
        r = self.client.patch(f"/api/boards/{bid}", data=json.dumps({"thickness_mm": 12.5}),
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.data)
        body = r.get_json()
        self.assertFalse(body["feasible"])
        b_by_dia = {}
        for sc in body["plan"]["combos"]:
            dia = sc["holes"][0]["diameter_mm"]
            b_by_dia[dia] = next(c for c in sc["combos"] if c["index"] == 1)
        self.assertFalse(b_by_dia[8]["available"])
        self.assertEqual(b_by_dia[8]["depths"], {})
        self.assertTrue(b_by_dia[6]["available"])
        dia6_depths = b_by_dia[6]["depths"] or {}
        self.assertEqual(sorted(dia6_depths.values()), [11.5, 11.5])
        # 新表状态如实记录，旧演示表停用
        self.assertEqual(body["plan"]["status"], "infeasible")
        self.assertIn("搭配 B 不可用", body["message"])
        self.assertEqual(body["board"]["plans"][0]["status"], "infeasible")
        self.assertEqual(body["board"]["plans"][1]["status"], "retired")


if __name__ == "__main__":
    unittest.main(verbosity=2)
