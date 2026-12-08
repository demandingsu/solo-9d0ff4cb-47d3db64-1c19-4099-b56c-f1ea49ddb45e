# 展板双面挂条 · 钻孔限深工作台（Flask + SQLite + Docker Compose）

木工在开钻前录入展板宽 / 高 / 厚（mm）与每根挂条两个固定孔的孔心、孔径；系统按
「沿竖边翻面、两面均以所见左上角量孔心」的约定做几何校验，为每根挂条按
**0.5 mm 刻度**生成 **A / B 两种钻深搭配**，枚举全部选组（最多 2¹⁶）选出
**全局最薄处余厚最大且严格为正**的一组，列出各孔限深与最薄处；师傅可回填实钻
深度（只能加深），系统自动停用旧方案表并按实测下界重排，排不出时给出提示且实测
照存。打开旧板时会复核在用表，含违规档位的旧表自动停用并提示重排。数据全部保存
在 SQLite。

## 快速开始（Docker Compose，推荐）

```bash
docker compose up --build
```

启动后浏览器打开：

- 演示入口：<http://localhost:8000>（同时映射了 <http://localhost:5000>）
- 右上角「⚡ 一键生成演示展板」会创建一块 1200×800×28 mm、4 根挂条 / 8 孔、
  含 3 对正反投影重叠的演示板，并直接给出最优方案（最薄余厚 4.0 mm）。

SQLite 数据库持久化在宿主机 `./data/board_depth.db`（挂载到容器 `/data`），
`docker compose down` 后数据保留；`docker compose down -v` 不影响该绑定挂载，
如需清空演示数据可删除 `./data/board_depth.db*` 或在网页里删除展板。

健康检查：`curl http://localhost:8000/api/health`。

## 本地运行（不用 Docker）

```bash
python3 -m pip install -r requirements.txt   # 或自行准备 Flask / gunicorn
python3 -m app.server                          # 默认 0.0.0.0:5000
# 数据库路径可用环境变量 DB_PATH 覆盖，默认 ./data/board_depth.db
```

容器启动命令等价于：

```bash
gunicorn -w 1 --threads 8 -b 0.0.0.0:5000 --timeout 60 app.server:create_app()
```

单进程多线程是为了 SQLite 演示场景避免多 worker 写竞争（已开 WAL 与 busy_timeout）。

## 自测

```bash
# 21 个 unittest（引擎 + Flask test client + 临时 SQLite），仅需 Flask
python3 -m unittest discover -s tests -v

# 交付自测脚本：引擎断言；设置 BASE_URL 后追加在线 HTTP 冒烟（21 项）
python3 scripts/selfcheck.py
BASE_URL=http://127.0.0.1:5000 python3 scripts/selfcheck.py
```

本次交付前的实测结果见文末「自测结果」。

## 目录结构

```
app/
  engine.py      # 纯核心：校验、翻面投影、重叠/余厚计算、双搭配生成、2^N 选优
  db.py         # SQLite schema、连接、仓储、方案版本快照
  server.py     # Flask 页面与 JSON API（create_app 工厂）
  demo.py       # 一键演示案例数据
templates/index.html   # 单页工作台（录入表单 + 投影图 + 方案表 + 实测回填 + 版本弹窗）
static/app.js          # 原生 JS 交互（无构建步骤）
static/styles.css
tests/           # test_engine.py / test_api.py（unittest）
scripts/selfcheck.py
Dockerfile  docker-compose.yml  requirements.txt
```

## 业务规则与算法

### 坐标与翻面

- 所有单位 mm；每面孔心 `(x, y)` 从**该面朝向观察者时所见左上角**量起，x 向右、y 向下。
- 板沿竖直边翻面（绕竖直轴转 180°，上下不变），背面坐标映射到正面基准坐标：

  ```
  x_正面 = W − x_背面 ,   y_正面 = y_背面
  ```

### 录入校验（服务端一次性收集全部中文错误）

- 宽 / 高 / 厚、孔径、孔心均为大于 0 的有限数；
- 孔口圆盘（半径 = 孔径/2）完整位于板内，允许与板边相切；
- **同面**任意两孔（含不同挂条之间）中心距 ≥ 两半径和，否则判重叠（相切允许）；
- 挂条 1–16 根；每根挂条必须恰好 2 个孔且同属一个面。

### 两种钻深搭配（每根挂条，全部按 0.5 mm 刻度排表）

每孔下界 `floor = max(工艺下限, 实测深度)`，其中工艺下限
`std_req = 0.5 mm 刻度向上取整(max(10, 1.5 × 孔径))`；重排不得浅于实测。

- **搭配 A · 稳妥限深**：取**达到下界的最浅 0.5 mm 刻度**
  `ceil_to_step(floor)`。例如实测回填 12.1 mm，A 档为 **12.5 mm**，
  不会回落到 12.0 mm（旧实现四舍五入导致限深浅于实测）。
- **搭配 B · 加深固定**：取**合规的最深 0.5 mm 刻度**
  `floor_to_step(min(floor + 6 mm, T − 1 mm))`，须同时满足：
  ① 达到同一下界；② 不超过原加深目标 `floor + 6 mm`；
  ③ 每孔孔底至少留 1 mm 板厚（即深度 ≤ 板厚 − 1）。
  B 档可以等于 A 档（如 13 mm 薄板，原目标与留底上限相同），但不会浅于 A。
- **B 组不可用**：某根挂条任一孔不存在合规 B 刻度时（典型如板厚
  12.5 mm、Ø8 孔下界 12 mm 而留 1 mm 后最深 11.5 mm），该挂条整组 B
  在**系统选优与手动预览中均不可用**并给出原因；A 档仍按原规则评估。
  排不出时提示中同时列出 B 不可用原因，A 档诊断照常保留。

### 余厚模型

对任一完整选组，计算所有临界点：

- 每个孔自身孔底（只减一孔）：`r_single = T − d`；
- 每对**正反投影相交（含相切）**孔的重叠区（减两孔）：`r_overlap = T − d₁ − d₂`。

全局最薄余厚 = 上述最小值；只有最小值 `> 1e-9` 才算「仍为正」的可行方案。

### 选优

枚举 N 根挂条的 `2^N` 种 A/B 选择（N≤16，最多 65536 次完整评估；某挂条
B 不可用时该维只有 A 一个候选，自动跳过），按字典序目标取最优：

1. 全部临界点余厚严格为正（不可行选组直接淘汰）；
2. 全局最薄余厚最大；
3. 并列时总钻深更小；
4. 再并列时组合位序更小（确定性，优先 A）。

若所有选组都不可行，返回具体诊断（哪一对重叠在最浅搭配下仍使余厚 ≤ 0），
并附上所有 B 档不可用的原因；网页红色提示且不产生生效方案。页面上也可手动
勾选任意 A/B 组合，调用 `POST /api/boards/<id>/evaluate` 即时预览最薄余厚，
不可用的 B 档会被禁用并返回 `409 B_UNAVAILABLE`，再一键恢复系统最优。

### 实测回填与旧表停用

- `POST /api/holes/<id>/actual {depth_mm}`：深度必须为正；新值不得小于已记录值
  （相等允许重复登记），违例返回 `409 ACTUAL_NOT_DEEPER`，原值不变；
- 每次回填追加 `depth_audit` 流水（只增），并把该板当前 `active` 方案全部置为
  `retired`（`retired_reason=actual_updated`），随后以实测为硬下界重新规划，
  写入新版本 `plan`（`active` 或 `infeasible`），完整保存双搭配、选组、余厚点；
- **打开旧板复核**：`GET /api/boards/<id>` 会按现行 0.5 mm 刻度 / B 档规则复核
  当前 `active` 表（A 是否为达到下界的最浅刻度、B 是否达到下界且不超目标并
  留足 1 mm 板厚、B 不可用时是否仍列出）。含违规档位时立即把该表置为
  `retired`（`retired_reason=rule_violation`），把违规明细写入该表快照的
  `meta.rule_violations`，响应带 `rule_check.violations` 供页面提示「重排」；
  合规表原样保留（`rule_check.compliant=true`）。历史版本、实测值与回填流水
  均不改动，仍可查看；
- 前端版本历史展示每版状态（当前生效 / 已停用 / 排不出方案）、停用原因与时间，
  可打开弹窗查看任意旧表快照。

## 主要 HTTP API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查 |
| GET | `/api/boards` | 展板列表（含最新方案状态/最薄余厚） |
| POST | `/api/boards` | 新建展板（body 含 dimensions + strips/holes），校验并生成 v1 方案 |
| POST | `/api/demo/boards` | 创建一键演示展板 |
| GET | `/api/boards/<id>` | 展板完整详情（孔、实测、方案版本、流水） |
| PATCH | `/api/boards/<id>` | 修改名称 / 宽高厚（整板重新校验并重排） |
| DELETE | `/api/boards/<id>` | 删除展板（级联） |
| POST | `/api/boards/<id>/strips` | 追加一根挂条（按全板校验，上限 16） |
| DELETE | `/api/strips/<id>` | 删除挂条并重排 |
| POST | `/api/holes/<id>/actual` | 回填实钻深度（只能加深；停用旧表 + 重排） |
| POST | `/api/boards/<id>/plans` | 手动重新枚举排方案 |
| POST | `/api/boards/<id>/evaluate` | 按手动选组即时评估（不落库）；选到不可用的 B 档返回 `409 B_UNAVAILABLE` |
| GET | `/api/plans/<plan_id>` | 查看某一方案版本快照（含已停用旧表） |

错误响应统一为 `{"ok": false, "error": "...", "errors": [...]}`（400/404/409）。

## 自测结果（本次环境实测）

- `python3 -m unittest discover -s tests`：**35/35 通过**
  （引擎 22 项 + API/持久化/工作流 13 项；新增覆盖 0.5 mm 刻度上下取整
  边界、实测 12.1 → A=12.5、B 的最深合规刻度与留底/目标约束、薄板整组
  B 不可用、手动预览拒绝 B、旧表违规停用与重排、合规旧表照用、改板厚后
  B 可用性变化）。
- `scripts/selfcheck.py`（`BASE_URL` 指向真实运行的 Flask）：**38/38 通过**
  （引擎 / 规则 19 项 + 在线 HTTP 19 项，含 `SELFCHECK_DB` 指向实际 SQLite 时的
  旧表违规停用、重排后 A=12.5、合规新表再次打开不停用）。
- jsdom 加载真实 `templates/index.html` + `static/app.js` 模拟用户操作：
  **23/23 通过**（列表渲染、薄板 B 单选禁用与「B 档不可用」文案、B 列显示 —、
  打开违规旧板显示停用提示与违规明细、重排后 A=12.5、合规表照用、
  旧版本弹窗可查看、手动预览与恢复最优；后端为真实 gunicorn + SQLite）。
- `docker compose config`（Compose v2.32.4 独立二进制）：**校验通过**，
  端口 `8000:5000` / `5000:5000` 与 `./data:/data` 绑定挂载解析正确。
- 另以 `python -m gunicorn ... app.server:create_app()` 按容器 CMD 形态启动
  （gunicorn 23.0.0 + Flask 3.1.3），`/api/health`、演示板、薄板、回填 12.1 mm、
  手动预览 409、旧表复核全部实测通过。
- `node --check static/app.js`、`python -m py_compile` 全部源码通过。

## 未完成项 / 已知限制

- 本交付沙箱**没有 Docker 守护进程且当前用户非 root**，因此未能在此环境实际执行
  `docker compose up --build` 与构建镜像；已用等价方式验证：Compose 文件经
  `docker compose config` 校验、容器启动命令（gunicorn + 应用工厂）实测可用、
  依赖版本与 `requirements.txt` 兼容。在有 Docker 的环境执行
  `docker compose up --build` 即可端到端验证。
- 未做真实浏览器截图 / 视觉走查；前端逻辑已用 jsdom 对真实脚本做事件级冒烟，
  但像素级排版、不同浏览器兼容性未逐一验证。
- 16 根挂条的最坏情形（65536 选组、每孔都需重新几何评估）在本沙箱约 **56 s**，
  页面请求可能超过 gunicorn `--timeout 60`；演示与常见 4–8 挂条规模远低于此
  （4 挂条演示板 < 0.1 s）。如要支持满 16 挂条可调大 CMD 超时或为选优加缓存，本次未改。
- 深度候选的工艺默认值（最小钻入 `max(10,1.5×孔径)`、加深 +6 mm、留底 1 mm、
  0.5 mm 刻度）是本工具采用的透明经验规则，可在 `app/engine.py` 顶部常量调整；
  题目未提供螺丝/锚栓规格，故未引入额外输入项。
- 单用户本地演示定位，无登录 / 多租户 / 并发锁；SQLite + 单 gunicorn 进程
  多线程足以覆盖演示与小规模木工工位使用。
- 未配置 CI；测试通过 `python3 -m unittest` 或 `scripts/selfcheck.py` 运行。
