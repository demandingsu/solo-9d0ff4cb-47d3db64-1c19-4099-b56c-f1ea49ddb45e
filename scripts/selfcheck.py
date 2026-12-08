#!/usr/bin/env python3
"""交付前自测脚本。

用法：
  python3 scripts/selfcheck.py                 # 仅跑核心引擎断言（无需 Flask）
  BASE_URL=http://127.0.0.1:5000 python3 scripts/selfcheck.py   # 额外跑在线 HTTP 冒烟

退出码 0 表示全部通过。
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import engine  # noqa: E402
from app.demo import DEMO_BOARD  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {detail}")


def engine_checks() -> None:
    print("== 引擎规则 ==")
    check("演示数据通过录入校验", engine.validate_board_payload(DEMO_BOARD) == [])

    result = engine.plan_board(DEMO_BOARD)
    check("演示案例存在可行方案", result["feasible"], result.get("message", ""))
    check("4 根挂条各有 2 种搭配", len(result["combos"]) == 4 and
          all(len(sc["combos"]) == 2 for sc in result["combos"]))
    check("枚举空间为 16", result["total_assignments"] == 16)
    check("最优最薄余厚 = 4.0 mm（28-12-12）",
          abs(result["report"]["min_residual_mm"] - 4.0) < 1e-6,
          str(result["report"]["min_residual_mm"]))
    check("最优选组为全 A",
          result["choice"] == {str(sc["strip_id"]): 0 for sc in result["combos"]})

    holes = engine.flatten_holes(DEMO_BOARD)
    pairs = engine.find_overlaps(holes, DEMO_BOARD["width_mm"])
    check("识别出 3 对正反投影重叠", len(pairs) == 3, f"got {len(pairs)}")

    # 翻面镜像：背面 x=1000 / W=1200 -> 投影 200
    h = next(h for h in holes if h["x_mm"] == 1000 and h["face"] == "back")
    px, py = engine.projected_xy(h, 1200)
    check("沿竖边翻面水平镜像 W-x", abs(px - 200) < 1e-9 and abs(py - 200) < 1e-9,
          f"({px},{py})")

    # 同面重叠拦截
    bad = {"width_mm": 300, "height_mm": 300, "thickness_mm": 20, "strips": [
        {"face": "front", "holes": [
            {"x_mm": 100, "y_mm": 100, "diameter_mm": 30},
            {"x_mm": 120, "y_mm": 100, "diameter_mm": 30}]}]}
    errs = engine.validate_board_payload(bad)
    check("同面重叠被拦截", any("同面" in e and "重叠" in e for e in errs), str(errs))

    # 无解场景：薄板 + 重合大孔
    impossible = {"width_mm": 200, "height_mm": 200, "thickness_mm": 10, "strips": [
        {"face": "front", "holes": [
            {"x_mm": 100, "y_mm": 100, "diameter_mm": 8},
            {"x_mm": 40, "y_mm": 40, "diameter_mm": 6}]},
        {"face": "back", "holes": [
            {"x_mm": 100, "y_mm": 100, "diameter_mm": 8},
            {"x_mm": 160, "y_mm": 40, "diameter_mm": 6}]}]}
    r = engine.plan_board(impossible)
    check("余厚非正时报排不出", not r["feasible"] and bool(r["diagnostics"]))

    print("== 0.5 mm 刻度与 B 档规则 ==")
    # 刻度边界：A 向上、B 向下
    check("A 档 12.1 → 12.5（不回落 12）",
          engine.ceil_to_step(12.1) == 12.5 and engine.ceil_to_step(12.0) == 12.0)
    check("B 档 13.9 → 13.5、14.0 → 14.0",
          engine.floor_to_step(13.9) == 13.5 and engine.floor_to_step(14.0) == 14.0)

    def thin_strip(thickness, actual=None, dia=8):
        return {"width_mm": 1200, "height_mm": 800, "thickness_mm": thickness,
                "strips": [{"id": 1, "seq": 1, "face": "front", "label": "S1", "holes": [
                    {"id": 1, "seq": 1, "x_mm": 200, "y_mm": 200, "diameter_mm": dia,
                     "actual_depth_mm": actual},
                    {"id": 2, "seq": 2, "x_mm": 900, "y_mm": 200, "diameter_mm": dia}]}]}

    sc = engine.build_combos(thin_strip(28, actual=12.1))[0]
    check("实测 12.1 → A=12.5、B=18.0（≤18.1 目标）",
          sc["holes"][0]["std_depth_mm"] == 12.5 and
          sc["holes"][0]["deep_depth_mm"] == 18.0)
    sc13 = engine.build_combos(thin_strip(13.0))[0]
    check("T=13 → B=12.0（留底 1.0 mm，等于 A 仍可用）",
          sc13["holes"][0]["deep_depth_mm"] == 12.0 and
          sc13["combos"][1]["available"])
    sc125 = engine.build_combos(thin_strip(12.5))[0]
    check("T=12.5 → 整组 B 不可用、原因可读",
          not sc125["combos"][1]["available"] and
          "搭配 B 不可用" in sc125["combos"][1]["unavailable_reason"])
    check("T=12.5 → A 仍为 12.0 且可评估",
          sc125["combos"][0]["depths"][sc125["holes"][0]["key"]] == 12.0)
    forced = engine.evaluate_selection(
        thin_strip(12.5), engine.build_combos(thin_strip(12.5)), {"1": 1})
    check("手动预览选不可用 B → 报告不可行", not forced["feasible"] and
          bool(forced["invalid_choices"]))
    legacy = engine.check_plan_compliance(
        thin_strip(28, actual=12.1),
        {"combos": engine.build_combos(thin_strip(28, actual=12.1)), "choice": {"1": 0}})
    check("合规表通过旧表复核", legacy["compliant"])
    bad_combos = engine.build_combos(thin_strip(28, actual=12.1))
    bad_combos[0]["combos"][0]["depths"][bad_combos[0]["holes"][0]["key"]] = 12.0
    bad = engine.check_plan_compliance(
        thin_strip(28, actual=12.1), {"combos": bad_combos, "choice": {"1": 0}})
    check("A=12.0 浅于实测 12.1 → 判违规待重排",
          bad["needs_replan"] and any("浅于下界" in v for v in bad["violations"]))


def http_json(base: str, method: str, path: str, payload=None):
    url = base.rstrip("/") + path
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, {"_raw": raw[:200]}
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            return e.code, {}


def http_checks(base: str) -> None:
    print(f"== 在线 HTTP 冒烟（{base}） ==")
    status, health = http_json(base, "GET", "/api/health")
    check("GET /api/health 200", status == 200 and health.get("ok") is True, str(health))

    status, demo = http_json(base, "POST", "/api/demo/boards", {})
    check("POST /api/demo/boards 201", status == 201, f"{status} {demo}")
    bid = demo["board"]["id"]
    hid = demo["board"]["strips"][0]["holes"][0]["id"]
    check("演示方案可行且最薄 4mm", demo.get("feasible") and
          abs(demo["plan"]["min_residual_mm"] - 4.0) < 1e-6)

    status, act = http_json(base, "POST", f"/api/holes/{hid}/actual", {"depth_mm": 12.1})
    check("回填实测 12.1mm 成功并重排", status == 200 and act.get("actual_saved"), str(act)[:300])
    info = next(h for h in act["plan"]["combos"][0]["holes"] if h["hole_id"] == hid)
    check("实测 12.1mm 后 A 档取 12.5mm（不回落 12）", info["std_depth_mm"] == 12.5,
          str(info))
    plans = act["board"]["plans"]
    check("旧演示表已停用、新表生效",
          any(p["status"] == "retired" and p["retired_reason"] == "actual_updated" for p in plans)
          and plans[0]["status"] == "active", str([(p["version"], p["status"]) for p in plans]))

    # 薄板：B 整组不可用、手动预览拒绝 B、A 仍可用
    status, thin = http_json(base, "POST", "/api/boards", {
        "name": "薄板冒烟", "width_mm": 600, "height_mm": 400, "thickness_mm": 12.5,
        "strips": [{"face": "front", "label": "薄板挂条", "holes": [
            {"x_mm": 150, "y_mm": 100, "diameter_mm": 8},
            {"x_mm": 450, "y_mm": 100, "diameter_mm": 8}]}]})
    check("薄板创建成功且 A 可行", status == 201 and thin.get("feasible"),
          f"{status} {str(thin)[:200]}")
    thin_b = next(c for c in thin["plan"]["combos"][0]["combos"] if c["index"] == 1)
    check("薄板 B 档标记不可用并给出原因",
          thin_b["available"] is False and "搭配 B 不可用" in thin_b["unavailable_reason"])
    sid = thin["plan"]["combos"][0]["strip_id"]
    status, prev = http_json(base, "POST", f"/api/boards/{thin['board']['id']}/evaluate",
                             {"choices": {str(sid): 1}})
    check("手动选不可用 B 返回 409 B_UNAVAILABLE",
          status == 409 and prev.get("code") == "B_UNAVAILABLE", str(prev)[:200])
    status, prev_a = http_json(base, "POST", f"/api/boards/{thin['board']['id']}/evaluate",
                               {"choices": {str(sid): 0}})
    check("手动选 A 仍可正常预览",
          status == 200 and prev_a["report"]["feasible"], str(prev_a)[:200])

    status, back = http_json(base, "POST", f"/api/holes/{hid}/actual", {"depth_mm": 9})
    check("更浅回填被 409 拒绝", status == 409 and back.get("code") == "ACTUAL_NOT_DEEPER",
          f"{status} {back}")

    # 打开旧板复核：把在用表改成旧规则 A=12.0（浅于实测 12.1）后重新打开
    import sqlite3  # noqa: E402
    db_file = os.environ.get("SELFCHECK_DB")
    if db_file and os.path.exists(db_file):
        # 用在同库新建的板上演练，避免影响前面已复核过的演示板
        status, victim = http_json(base, "POST", "/api/demo/boards", {})
        vbid = victim["board"]["id"]
        vhid = victim["board"]["strips"][0]["holes"][0]["id"]
        http_json(base, "POST", f"/api/holes/{vhid}/actual", {"depth_mm": 12.1})
        conn = sqlite3.connect(db_file)
        row = conn.execute(
            "SELECT id, combos_json FROM plan WHERE board_id = ? AND status = 'active'"
            " ORDER BY version DESC LIMIT 1", (vbid,)).fetchone()
        if row:
            combos = json.loads(row[1])
            combos[0]["combos"][0]["depths"]["h%d" % vhid] = 12.0
            conn.execute("UPDATE plan SET combos_json = ? WHERE id = ?",
                         (json.dumps(combos, ensure_ascii=False), row[0]))
            conn.commit()
        conn.close()
        status, opened = http_json(base, "GET", f"/api/boards/{vbid}")
        chk = opened["board"].get("rule_check", {})
        check("打开旧板识别违规在用表并停用",
              chk.get("needs_replan") and
              opened["board"]["plan"]["status"] == "retired" and
              opened["board"]["plan"]["retired_reason"] == "rule_violation",
              str(chk)[:300])
        status, replan = http_json(base, "POST", f"/api/boards/{vbid}/plans", {})
        info2 = next(h for h in replan["plan"]["combos"][0]["holes"] if h["hole_id"] == vhid)
        check("重排后新表生效且 A=12.5",
              status == 200 and replan["plan"]["status"] == "active" and
              info2["std_depth_mm"] == 12.5)
        status, again = http_json(base, "GET", f"/api/boards/{vbid}")
        check("合规新表再次打开不再停用",
              not again["board"]["rule_check"]["needs_replan"] and
              again["board"]["plan"]["status"] == "active")
    else:
        print("  [SKIP] 旧表停用在线复核（未提供 SELFCHECK_DB 可写库路径）")

    status, bad = http_json(base, "POST", "/api/boards", {
        "name": "校验冒烟", "width_mm": 100, "height_mm": 100, "thickness_mm": 20,
        "strips": [{"face": "front", "holes": [
            {"x_mm": 10, "y_mm": 50, "diameter_mm": 40},
            {"x_mm": 50, "y_mm": 50, "diameter_mm": 6}]}]})
    check("越界孔位返回 400 与错误清单", status == 400 and bool(bad.get("errors")), str(bad)[:300])

    status, page = http_json(base, "GET", "/")
    check("首页 HTML 可访问", status == 200)
    for asset in ("/static/app.js", "/static/styles.css"):
        try:
            with urllib.request.urlopen(base.rstrip("/") + asset, timeout=10) as resp:
                check(f"静态资源 {asset} 200", resp.status == 200)
        except Exception as e:  # noqa: BLE001
            check(f"静态资源 {asset} 200", False, str(e))

    status, lst = http_json(base, "GET", "/api/boards")
    check("展板列表含刚创建的记录", status == 200 and any(b["id"] == bid for b in lst.get("boards", [])))


def main() -> int:
    engine_checks()
    base = os.environ.get("BASE_URL")
    if base:
        http_checks(base)
    print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
