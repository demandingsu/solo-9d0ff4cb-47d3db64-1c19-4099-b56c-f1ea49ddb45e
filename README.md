# 展板双面挂条 · 钻孔限深工作台（Flask + SQLite + Docker Compose）

木工在开钻前录入展板宽 / 高 / 厚（mm）与每根挂条两个固定孔的孔心、孔径；系统按
「沿竖边翻面、两面均以所见左上角量孔心」的约定做几何校验，为每根挂条生成
**两种钻深搭配**，枚举全部选组（最多 2¹⁶）选出**全局最薄处余厚最大且严格为正**
的一组，列出各孔限深与最薄处；师傅可回填实钻深度（只能加深），系统自动停用旧
方案表并按实测下界重排，排不出时给出提示且实测照存。数据全部保存在 SQLite。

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

### 两种钻深搭配（每根挂条）

每孔工艺标准深 `std = 0.5 mm 刻度向上取整(max(10, 1.5 × 孔径))`；若已有实测，
`std` 取 `max(标准深, 实测)`（重排不得浅于实测）。

- **搭配 A · 稳妥限深**：两孔均取 `std`（余厚最大的基础档）；
- **搭配 B · 加深固定**：两孔在 `std` 上各加 6 mm，并受 `板厚 − 1 mm` 留底约束。

### 余厚模型

对任一完整选组，计算所有临界点：

- 每个孔自身孔底（只减一孔）：`r_single = T − d`；
- 每对**正反投影相交（含相切）**孔的重叠区（减两孔）：`r_overlap = T − d₁ − d₂`。

全局最薄余厚 = 上述最小值；只有最小值 `> 1e-9` 才算「仍为正」的可行方案。

### 选优

枚举 N 根挂条的 `2^N` 种 A/B 选择（N≤16，最多 65536 次完整评估），按字典序目标
取最优：

1. 全部临界点余厚严格为正（不可行选组直接淘汰）；
2. 全局最薄余厚最大；
3. 并列时总钻深更小；
4. 再并列时组合位序更小（确定性，优先 A）。

若所有选组都不可行，返回具体诊断（哪一对重叠在最浅搭配下仍使余厚 ≤ 0），
网页红色提示且不产生生效方案。页面上也可手动勾选任意 A/B 组合，调用
`POST /api/boards/<id>/evaluate` 即时预览最薄余厚，再一键恢复系统最优。

### 实测回填与旧表停用

- `POST /api/holes/<id>/actual {depth_mm}`：深度必须为正；新值不得小于已记录值
  （相等允许重复登记），违例返回 `409 ACTUAL_NOT_DEEPER`，原值不变；
- 每次回填追加 `depth_audit` 流水（只增），并把该板当前 `active` 方案全部置为
  `retired`（`retired_reason=actual_updated`），随后以实测为硬下界重新规划，
  写入新版本 `plan`（`active` 或 `infeasible`），完整保存双搭配、选组、余厚点；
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
| POST | `/api/boards/<id>/evaluate` | 按手动选组即时评估（不落库） |
| GET | `/api/plans/<plan_id>` | 查看某一方案版本快照（含已停用旧表） |

错误响应统一为 `{"ok": false, "error": "...", "errors": [...]}`（400/404/409）。

## 自测结果（本次环境实测）

- `python3 -m unittest discover -s tests`：**21/21 通过**
  （引擎 12 项 + API/持久化/工作流 9 项；含翻面镜像、同面重叠、相切允许、
  16 条上限、双搭配数量、2⁴ 选优数值 4.0 mm、交叉搭配枚举、无解诊断、
  实测下界、单调回填 409、无解时实测照存且旧表停用、跨应用实例 SQLite 持久化）。
- `scripts/selfcheck.py`（`BASE_URL` 指向真实运行的 Flask）：**21/21 通过**。
- jsdom 加载真实 `templates/index.html` + `static/app.js` 模拟用户操作：
  **26/26 通过**（列表渲染、一键演示、8 行孔表、SVG 圆、选组卡/单选、
  手动切 B 预览变非正、恢复最优、回填 20 mm 触发无解红提示且实测保留、
  UI 拒绝变浅回填、表单填示例新建、旧版本弹窗开关）。
- `docker compose config`（Compose v2.32.4 独立二进制）：**校验通过**，
  端口 `8000:5000` / `5000:5000` 与 `./data:/data` 绑定挂载解析正确。
- 另以 `python -m gunicorn ... app.server:create_app()` 按容器 CMD 形态启动，
  `/api/health` 与 `POST /api/demo/boards` 均正常（最薄 4.0 mm）。
- `node --check static/app.js`、`python -m py_compile` 全部源码通过。

## 未完成项 / 已知限制

- 本交付沙箱**没有 Docker 守护进程且当前用户非 root**，因此未能在此环境实际执行
  `docker compose up --build` 与构建镜像；已用等价方式验证：Compose 文件经
  `docker compose config` 校验、容器启动命令（gunicorn + 应用工厂）实测可用、
  依赖版本与 `requirements.txt` 兼容。在有 Docker 的环境执行
  `docker compose up --build` 即可端到端验证。
- 未做真实浏览器截图 / 视觉走查；前端逻辑已用 jsdom 对真实脚本做事件级冒烟，
  但像素级排版、不同浏览器兼容性未逐一验证。
- 深度候选的工艺默认值（最小钻入 `max(10,1.5×孔径)`、加深 +6 mm、留底 1 mm、
  0.5 mm 刻度）是本工具采用的透明经验规则，可在 `app/engine.py` 顶部常量调整；
  题目未提供螺丝/锚栓规格，故未引入额外输入项。
- 单用户本地演示定位，无登录 / 多租户 / 并发锁；SQLite + 单 gunicorn 进程
  多线程足以覆盖演示与小规模木工工位使用。
- 未配置 CI；测试通过 `python3 -m unittest` 或 `scripts/selfcheck.py` 运行。
