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


if __name__ == "__main__":
    unittest.main(verbosity=2)
