"""Flask 应用：页面路由 + JSON API。

启动（本地自测）：
    PYTHONPATH=/tmp/pylibs python3 -m app.server
容器内由 gunicorn 加载 ``app.server:create_app``。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, render_template, request

from . import db, engine
from .demo import DEMO_BOARD

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _depth_from_body(data: dict[str, Any]) -> tuple[float | None, list[str]]:
    errors: list[str] = []
    depth = engine.as_number(data.get("depth_mm"), "实钻深度", errors, max_value=100000)
    return depth, errors


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder=str(PROJECT_ROOT / "templates"),
        static_folder=str(PROJECT_ROOT / "static"),
    )
    app.config["JSON_AS_ASCII"] = False  # 兼容旧配置项
    app.json.ensure_ascii = False

    db.init_db()
    app.teardown_appcontext(db.close_db)

    # ------------------------------------------------------------------ page
    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/health")
    def health():
        return jsonify(ok=True, service="board-depth", version="1.0.0",
                       db_path=db.DB_PATH)

    # ---------------------------------------------------------------- boards
    @app.get("/api/boards")
    def list_boards():
        conn = db.get_db()
        return jsonify(ok=True, boards=db.list_boards(conn))

    @app.post("/api/boards")
    def create_board():
        data = request.get_json(silent=True) or {}
        errors = engine.validate_board_payload(data)
        if errors:
            return jsonify(ok=False, error="录入校验未通过", errors=errors), 400

        conn = db.get_db()
        board_id = db.create_board(conn, data)
        board = db.load_board(conn, board_id)
        result = engine.plan_board(board)  # type: ignore[arg-type]
        plan = db.insert_plan(conn, board_id, result, source="create")
        detail = db.board_detail(conn, board_id)
        return jsonify(ok=result["feasible"], feasible=result["feasible"],
                       message=result["message"], plan=plan, board=detail), 201

    @app.post("/api/demo/boards")
    def create_demo_board():
        conn = db.get_db()
        errors = engine.validate_board_payload(DEMO_BOARD)
        if errors:  # 演示数据本身必须合法
            return jsonify(ok=False, error="演示数据校验失败", errors=errors), 500
        board_id = db.create_board(conn, DEMO_BOARD)
        board = db.load_board(conn, board_id)
        result = engine.plan_board(board)  # type: ignore[arg-type]
        plan = db.insert_plan(conn, board_id, result, source="demo")
        detail = db.board_detail(conn, board_id)
        return jsonify(ok=result["feasible"], feasible=result["feasible"],
                       message=result["message"], plan=plan, board=detail), 201

    @app.get("/api/boards/<int:board_id>")
    def get_board(board_id: int):
        conn = db.get_db()
        detail = db.board_detail(conn, board_id)
        if detail is None:
            return jsonify(ok=False, error="展板不存在"), 404

        # 打开旧板：按现行 0.5 mm 刻度 / B 档规则复核「在用表」。
        # 含违规档位（如 A 档浅于实测 12.1 mm、B 档越过加深目标或留底不足）
        # 时立即停用旧表并提示重排；合规表照用。历史快照与实测流水不动。
        active = detail.get("plan")
        rule_check = {"checked": False, "compliant": True,
                      "needs_replan": False, "violations": [],
                      "rules": [engine.describe_combo_rule(0),
                                engine.describe_combo_rule(1)]}
        if active and active.get("status") == "active":
            rule_check = engine.check_plan_compliance(detail, active)
            if rule_check["needs_replan"]:
                plan_id = active["id"]
                db.retire_active_plans(conn, board_id, reason="rule_violation")
                db.record_plan_rule_violations(conn, plan_id, rule_check["violations"])
                detail = db.board_detail(conn, board_id)
                latest = detail.get("plan") or {}
                stale = (latest.get("meta") or {}).get("rule_violations") or []
                if stale:
                    latest["rule_violations"] = stale
        detail["rule_check"] = rule_check
        return jsonify(ok=True, board=detail)

    @app.delete("/api/boards/<int:board_id>")
    def delete_board(board_id: int):
        conn = db.get_db()
        if db.load_board(conn, board_id) is None:
            return jsonify(ok=False, error="展板不存在"), 404
        db.delete_board(conn, board_id)
        return jsonify(ok=True)

    @app.patch("/api/boards/<int:board_id>")
    def update_board(board_id: int):
        data = request.get_json(silent=True) or {}
        conn = db.get_db()
        board = db.load_board(conn, board_id)
        if board is None:
            return jsonify(ok=False, error="展板不存在"), 404

        patch: dict[str, Any] = {}
        for key in ("name", "width_mm", "height_mm", "thickness_mm"):
            if key in data:
                patch[key] = data[key]
        candidate = dict(board)
        candidate.update({k: v for k, v in patch.items() if k != "name"})
        if "name" in patch:
            candidate["name"] = patch["name"]
        errors = engine.validate_board_payload(candidate)
        if errors:
            return jsonify(ok=False, error="修改后的数据校验未通过", errors=errors), 400

        db.update_board_dims(conn, board_id, patch)
        db.retire_active_plans(conn, board_id, reason="board_updated")
        updated = db.load_board(conn, board_id)
        result = engine.plan_board(updated)  # type: ignore[arg-type]
        plan = db.insert_plan(conn, board_id, result, source="regenerate")
        detail = db.board_detail(conn, board_id)
        return jsonify(ok=result["feasible"], feasible=result["feasible"],
                       message=result["message"], plan=plan, board=detail)

    # ---------------------------------------------------------------- strips
    @app.post("/api/boards/<int:board_id>/strips")
    def add_strip(board_id: int):
        strip = request.get_json(silent=True) or {}
        conn = db.get_db()
        board = db.load_board(conn, board_id)
        if board is None:
            return jsonify(ok=False, error="展板不存在"), 404
        if len(board["strips"]) >= engine.MAX_STRIPS:
            return jsonify(ok=False,
                           error=f"每块展板最多 {engine.MAX_STRIPS} 根挂条"), 400

        candidate = {
            "width_mm": board["width_mm"],
            "height_mm": board["height_mm"],
            "thickness_mm": board["thickness_mm"],
            "strips": board["strips"] + [strip],
        }
        errors = engine.validate_board_payload(candidate)
        if errors:
            return jsonify(ok=False, error="挂条校验未通过", errors=errors), 400

        db.add_strip(conn, board_id, strip)
        db.retire_active_plans(conn, board_id, reason="strips_changed")
        updated = db.load_board(conn, board_id)
        result = engine.plan_board(updated)  # type: ignore[arg-type]
        plan = db.insert_plan(conn, board_id, result, source="regenerate")
        detail = db.board_detail(conn, board_id)
        return jsonify(ok=result["feasible"], feasible=result["feasible"],
                       message=result["message"], plan=plan, board=detail), 201

    @app.delete("/api/strips/<int:strip_id>")
    def remove_strip(strip_id: int):
        conn = db.get_db()
        board_id = db.delete_strip(conn, strip_id)
        if board_id is None:
            return jsonify(ok=False, error="挂条不存在"), 404
        db.retire_active_plans(conn, board_id, reason="strips_changed")
        board = db.load_board(conn, board_id)
        result = engine.plan_board(board)  # type: ignore[arg-type]
        plan = db.insert_plan(conn, board_id, result, source="regenerate")
        detail = db.board_detail(conn, board_id)
        return jsonify(ok=result["feasible"], feasible=result["feasible"],
                       message=result["message"], plan=plan, board=detail)

    # ---------------------------------------------------------------- actuals
    @app.post("/api/holes/<int:hole_id>/actual")
    def backfill_actual(hole_id: int):
        data = request.get_json(silent=True) or {}
        depth, errors = _depth_from_body(data)
        if errors:
            return jsonify(ok=False, error="实钻深度无效", errors=errors), 400

        conn = db.get_db()
        hole = db.get_hole(conn, hole_id)
        if hole is None:
            return jsonify(ok=False, error="孔不存在"), 404

        status, old = db.record_actual_depth(
            conn, hole_id, depth, note=str(data.get("note", "") or "")
        )
        if status == "not_deeper":
            return jsonify(
                ok=False, code="ACTUAL_NOT_DEEPER",
                error=f"实钻记录只能加深：该孔已回填 {old:g} mm，"
                      f"不能改为 {depth:g} mm。",
                current_actual_depth_mm=old,
            ), 409

        board_id = int(hole["board_id"])
        # 实测一更新：立即停用旧方案表，再按实测下界重排
        db.retire_active_plans(conn, board_id, reason="actual_updated")
        board = db.load_board(conn, board_id)
        result = engine.plan_board(board)  # type: ignore[arg-type]
        plan = db.insert_plan(conn, board_id, result, source="actual_replan")
        detail = db.board_detail(conn, board_id)
        return jsonify(
            ok=result["feasible"], feasible=result["feasible"],
            message=result["message"], plan=plan, board=detail,
            actual_saved=True, actual_depth_mm=depth,
        )

    # ---------------------------------------------------------------- plans
    @app.get("/api/plans/<int:plan_id>")
    def get_plan(plan_id: int):
        conn = db.get_db()
        plan = db.get_plan(conn, plan_id)
        if plan is None:
            return jsonify(ok=False, error="方案版本不存在"), 404
        return jsonify(ok=True, plan=plan)

    @app.post("/api/boards/<int:board_id>/plans")
    def regenerate_plan(board_id: int):
        conn = db.get_db()
        board = db.load_board(conn, board_id)
        if board is None:
            return jsonify(ok=False, error="展板不存在"), 404
        db.retire_active_plans(conn, board_id, reason="manual_regenerate")
        result = engine.plan_board(board)  # type: ignore[arg-type]
        plan = db.insert_plan(conn, board_id, result, source="generate")
        detail = db.board_detail(conn, board_id)
        return jsonify(ok=result["feasible"], feasible=result["feasible"],
                       message=result["message"], plan=plan, board=detail)

    @app.post("/api/boards/<int:board_id>/evaluate")
    def evaluate_choice(board_id: int):
        """按用户在页面上手动勾选的选组做一次即时余厚评估（不落库）。"""
        data = request.get_json(silent=True) or {}
        conn = db.get_db()
        board = db.load_board(conn, board_id)
        if board is None:
            return jsonify(ok=False, error="展板不存在"), 404
        combos = engine.build_combos(board)
        if not combos:
            return jsonify(ok=False, error="尚未添加挂条"), 400

        raw_choice = data.get("choices") or {}
        if not isinstance(raw_choice, dict):
            return jsonify(ok=False, error="choices 必须是 {strip_id: combo_index}"), 400
        valid_ids = {str(sc["strip_id"]) for sc in combos}
        choice: dict[str, int] = {}
        for key, value in raw_choice.items():
            if str(key) not in valid_ids:
                return jsonify(ok=False, error=f"未知挂条 id：{key}"), 400
            try:
                idx = int(value)
            except (TypeError, ValueError):
                return jsonify(ok=False, error=f"搭配序号必须是 0 或 1（{key}）"), 400
            if idx not in (0, 1):
                return jsonify(ok=False, error=f"搭配序号只能是 0 或 1（{key}）"), 400
            choice[str(key)] = idx

        # 手动预览也遵守同一规则：任一挂条 B 档不可用时不得选 B
        blocked = [
            {"strip_id": sc["strip_id"], "label": sc.get("label", ""),
             "reason": next((c.get("unavailable_reason", "") for c in sc["combos"]
                             if c.get("index") == 1), "")}
            for sc in combos
            if choice.get(str(sc["strip_id"]), 0) == 1
            and not engine.combo_available(sc, 1)
        ]
        if blocked:
            return jsonify(
                ok=False, code="B_UNAVAILABLE",
                error="该挂条的搭配 B 不可用（无合规刻度），请改选搭配 A。",
                blocked_b=blocked,
            ), 409

        report = engine.evaluate_selection(board, combos, choice)
        return jsonify(ok=True, report=report, combos=combos, choice=choice,
                       unavailable_b_strips=engine.unavailable_b_strips(combos))

    @app.errorhandler(404)
    def not_found(_err):
        if request.path.startswith("/api/"):
            return jsonify(ok=False, error="接口不存在"), 404
        return render_template("index.html"), 404

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, threaded=True)
