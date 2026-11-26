# TSN 两跳相机触发帧送达核验服务（FastAPI + Docker Compose）

产线网管调整门控表（Gate Control List）前，用本服务核验：周期上报的相机触发帧
经过两跳 TSN 后，在给定的第二跳/第一跳时钟偏差范围内，是否**始终**能在统一时限内送达。

- 提交重复周期（整数 µs，`1..1000`）、最多 4 帧（首跳入队偏移 + 两跳发送耗时）
- 每跳一个按**本地时钟**配置、不跨周期、短于周期的开门窗
- 第二跳时钟减第一跳时钟的偏差范围限制在 `[-20, 20] µs`，对其中**每个整数偏差**
  从空队列开始连续推演
- 输出每个偏差下“是否始终按时”；若有误期，给出**首个**到期仍未送达的帧：
  编号、周期序号，以及到期时刻两跳已发生的入队 / 起发 / 发完时刻（未发生为 `null`）

## 1. 快速开始

```bash
docker compose up --build
```

- 接口文档（Swagger UI）：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/health>
- 核验接口：`POST http://localhost:8000/api/v1/verify`（另有短路径 `POST /verify`）

端口冲突时可改 `docker-compose.yml` 的 `ports`，或：

```bash
BASE_URL=http://localhost:8000 bash examples/try.sh
```

也可以直接逐个试：

```bash
curl -sS -X POST http://localhost:8000/api/v1/verify \
  -H 'Content-Type: application/json' \
  --data @examples/request_pass.json | python3 -m json.tool

curl -sS -X POST http://localhost:8000/api/v1/verify \
  -H 'Content-Type: application/json' \
  --data @examples/request_offset_threshold.json | python3 -m json.tool

curl -sS -X POST http://localhost:8000/api/v1/verify \
  -H 'Content-Type: application/json' \
  --data @examples/request_build_up_miss.json | python3 -m json.tool
```

三个示例的实测结论见下文“示例与实测结果”。

## 2. 请求字段

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `period_us` | 是 | 重复周期 T，整数，`1..1000` µs |
| `deadline_us` | 否 | 统一送达时限，从**本帧**首跳入队起算，`1..T`；缺省等于 T（最长一个周期） |
| `clock_offset_range_us` | 否 | `[min, max]`，第二跳时钟 − 第一跳时钟的偏差范围，端点均在 `[-20,20]`；范围内每个整数偏差都评估 |
| `clock_offset_us` | 否 | 单一固定偏差的简写（min=max） |
| `offset_min_us` / `offset_max_us` | 否 | 直接给范围端点（缺省均为 0） |
| `hop1_gate` / `hop2_gate` | 是 | `{"open_us": o, "close_us": c}`，各跳本地时钟的周期门窗，要求 `0 ≤ o < c ≤ T` 且 `c-o < T` |
| `frames` | 是 | `1..4` 帧，**数组顺序即提交顺序**（同时刻的决胜顺序） |
| `frames[].id` | 否 | 调用方编号/名称，原样回显 |
| `frames[].enqueue_offset_us` | 是 | 周期内首跳入队时刻，`0..T-1` |
| `frames[].hop1_tx_us` / `hop2_tx_us` | 是 | 两跳发送耗时（整数 µs，`≥0`） |
| `include_trace` | 否 | `true` 时附带每帧排程时间（调试用，最多 2000 条） |

> 为方便对接，常用别名字段也能识别，例如顶层 `period`/`period_duration_us`、
> `offset_range_us`/`offset_range`、`frame_configs`/`gate1`/`gate2`，门窗的
> `open/close`、`start/end`，帧的 `id/name`、`enqueue_us`、`tx1/tx2` 等；
> 也接受 `gates: {hop1, hop2}` 嵌套和常见中文键（`周期`、`偏差范围`、`帧`、
> `首跳入队时刻`、`一跳/二跳发送耗时`、`开门时刻/关门时刻` 等）。

请求示例：

```json
{
  "period_us": 1000,
  "deadline_us": 1000,
  "clock_offset_range_us": [-20, 20],
  "hop1_gate": { "open_us": 0, "close_us": 900 },
  "hop2_gate": { "open_us": 40, "close_us": 980 },
  "frames": [
    { "id": "cam-front", "enqueue_offset_us": 0, "hop1_tx_us": 90, "hop2_tx_us": 120 },
    { "id": "cam-left",  "enqueue_offset_us": 120, "hop1_tx_us": 90, "hop2_tx_us": 120 }
  ]
}
```

## 3. 时间与调度语义（实现口径）

所有计算都是**整数微秒**，无浮点。

1. **统一时间轴**：令第一跳时钟即统一时间轴（其读数 = 统一时刻 t）。
   固定偏差 `δ = clock2 − clock1` 后，统一时刻 t 在第二跳时钟读 `t + δ`；
   第二跳门窗相位 `[o2,c2]` 换算到统一时间轴为 `[o2−δ, c2−δ]`，仍按 T 周期重复。
2. **帧顺序**：实例按首跳入队绝对时刻 `kT + enqueue_offset` 排序，同刻按提交顺序。
   第一跳 FIFO 串行发送；第一跳发完的时刻才进入第二跳队列，因此第二跳顺序与之一致。
3. **尽早发送 + 整帧在窗内**：从“入队时刻/上一帧发完时刻”的较大值开始，找最早的
   整数起发点 s，使 `s + tx ≤ close`（**恰好关门发完允许**，等号成立）。
   当前窗剩余长度不够整帧时，不半截发送，等下一个周期门窗（与 802.1Qbv
   “门关闭前来不及发完整帧就不起发”的实际行为一致）。
4. **首跳发完才入第二跳**：`enqueue2 = finish1`（同一物理瞬间，第二跳本地读数为
   `finish1 + δ`）。
5. **时限判定**：第二跳发完（送达）时刻 `f2 ≤ enqueue1 + deadline_us` 为按时；
   `f2` 不存在（帧比门窗长，永远无法整帧入窗）或大于到期时刻即为误期。
6. **首个误期帧**：按时间顺序推演时遇到的第一个误期帧，就是到期时刻最早的未送达帧。

### 如何判定“始终”按时（而不是只看几个周期）

到达、门窗、排序全部以 T 为周期，调度是确定性的。每个周期算完后，记录该周期最后一帧
两跳“发完时刻相对本周期零点”的余数对 `(r1,r2)`。该状态唯一决定下一周期的全部排程：

- 若余数对在某个周期**重复**，之后的整张时刻表只会整体平移若干个 T，因此未来不会再出现新误期 → `verdict = "pass"`，并在 `cycle` 中给出周期编号证据；
- 从空队列出发，该余数序列分量单调不减；在“尚未误期”的轨迹上余数是有界整数
  （`r ∈ [最后一帧入队偏移, 该偏移+deadline]`，跨度 ≤ T），所以必然很快到达重复状态，
  数学上不需要无限推演，也不会漏判积压型误期。
- 若中途误期，立即停止并输出首个误期报告（含它实际是在第几个周期积压后才超时）。

## 4. 误期报告怎么读

`results[]` 中每个偏差一项：

```jsonc
{
  "offset_us": 16,
  "verdict": "deadline_miss",      // 或 "pass"
  "always_on_time": false,
  "first_miss": {
    "frame_no": 1,                 // 提交顺序编号（1 起）
    "frame_id": "cam-trigger",
    "period_no": 1,                // 第几个重复周期（1 起；另有 0 基 period_index）
    "deadline": { "timeline_us": 400, "hop1_local_us": 400, "hop2_local_us": 436 },
    "hop1": {
      "enqueue_at": { "timeline_us": 0,   "local_us": 0 },
      "start_at":   { "timeline_us": 0,   "local_us": 0 },
      "finish_at":  { "timeline_us": 100, "local_us": 100 }
    },
    "hop2": {
      "enqueue_at": { "timeline_us": 100, "local_us": 116 },
      "start_at": null,             // 到期(400)时还没起发 -> null
      "finish_at": null
    },
    "planned": { /* 完整排程，即使晚于到期也列出，便于定位门冲突 */ },
    "late_by_us": 684
  }
}
```

- `hop1/hop2` 下的 `enqueue_at/start_at/finish_at`：**仅当时刻 ≤ 到期时刻才给值**，
  否则为 `null`（恰好到期的事件算“已发生”，会列出）。
- 每个时刻同时给 `timeline_us`（统一时间轴 = 一跳时钟）和 `local_us`（该跳本地时钟；
  二跳 = 统一时刻 + δ）。
- `planned` 保留引擎为该帧排出的完整时刻（含到期之后的起发/发完，或因帧比窗长而为
  `null`），并给出机器可读 `reason`：
  `delivery_after_deadline` / `hop1_frame_longer_than_gate_window` /
  `hop2_frame_longer_than_gate_window` / `hop1_no_feasible_gate_slot` /
  `hop2_no_feasible_gate_slot`。

顶层汇总：`all_offsets_pass`、`pass_offsets_us`、`miss_offsets_us`、
`pass_count/miss_count` 等。

## 5. 抓包窗口排程跟踪（相机错拍核对）

网管拿交换机抓包核对“预计发帧时刻”时，在原核验请求上**追加一个窗口**即可，
`POST /api/v1/verify` 与短路径 `POST /verify` 都支持：

```jsonc
"window": { "hop": 1, "start_us": 130, "end_us": 1200 }
// 二跳：{ "hop": 2, "start_us": 140, "end_us": 2140, "clock_offset_us": 10 }
```

- `hop`：选哪一跳，`1`/`2`（也接受 `"hop1"`、`"hop2"`、`hop_no`、0 基 `hop_index` 等）。
- `start_us` / `end_us`：**该跳本地时钟**的起止微秒（二跳本地 = 统一时刻 + δ），
  整数；要求 `end ≥ start` 且 `end − start ≤ 2T`（恰好两个周期允许），否则 `422`。
- 固定钟差 δ 取 `window.clock_offset_us`；未给时沿用请求里的单一固定偏差
  （`clock_offset_us` 或 `[d,d]`）。
- 窗口字段也支持常见别名：顶层 `capture_window` / `schedule_window` /
  `query_window` / `tracking_window` / `hop1_window` / `hop2_window`，
  或 `window: [start, end]`、`[hop, start, end]`，以及平铺的
  `hop + start_us + end_us`、query string `?hop=1&start_us=..&end_us=..`。

返回在原报告上增加 `window`（同一份列表也挂在 `transmissions`、
`window_schedule`、`capture_window`、`window_trace` 等别名键，以及对应
`results[]` 项内）：

```jsonc
"window": {
  "hop": 1, "start_us": 130, "end_us": 1200, "count": 5,
  "transmissions": [
    {
      "frame_no": 2, "frame_id": "cam-left",
      "period_no": 1, "period_index": 0,   // 首跳入队所在周期（1 基 / 0 基）
      "start_local_us": 120, "finish_local_us": 210,   // 完整本地起发/发完
      "start_at":  { "timeline_us": 120, "local_us": 120 },
      "finish_at": { "timeline_us": 210, "local_us": 210 },
      "hop1": { … }, "hop2": { … }        // 两跳完整时刻，便于交叉核对
    }
  ]
}
```

口径（与题意逐条对应）：

1. **半开区间**：发送区间取 `[start, finish)`，查询窗口取 `[start_us, end_us)`，
   都含起点、不含终点。发送恰在窗口起点发完 → 不算；恰在窗口终点发完 → 算；
   起发恰在窗口终点 → 不算。
2. **窗口开头已经在发的也要算**：只要两区间有交叠就列入，且给的是**完整**
   起发/发完时刻，不按窗口裁切。
3. **零耗时帧**（`start == finish`）按**起发时刻**归窗：
   `start_us ≤ s < end_us` 才列入。
4. **周期字段是“首跳入队的周期”**：帧可能因排队在下一周期的门窗才起发，
   `period_no/period_index` 仍是它首跳入队的那个周期，不是实际发帧的周期。
5. **启动阶段以空队列推演为准**：周期 0 从空队列真实排起，保留启动瞬态，
   **不拿稳态相位倒推**（稳态模板在启动周期可能差几 µs）。
6. **一亿周期以后也是 O(1)**：复用上文的余数周期检测；命中重复状态后，
   任意大周期 `K` 都换算到重复块内的等价周期、按整周期平移重建，
   只物化窗口附近 O(1) 个周期（约 5–7 个、每周期 ≤4 帧），
   耗时与 `K` 的大小无关。
7. **核验未通过只回原结果**：只要 `all_offsets_pass=false`（含任一偏差
   误期/无结论），响应与“不带 window 的同一请求”逐字段一致，
   **不含任何窗口时序键**。不传 `window` 的请求行为完全照旧。

可直接调用的请求文件：

```bash
# 窗口内 5 条：含“开头已在发”和“跨过窗口终点”的发送
curl -sS -X POST http://localhost:8000/api/v1/verify \
  -H 'Content-Type: application/json' \
  --data @examples/request_window_capture.json | python3 -m json.tool

# 一亿周期后的二跳窗口（/verify 短路径同样可用），实测 ~0.1 s
curl -sS -X POST http://localhost:8000/verify \
  -H 'Content-Type: application/json' \
  --data @examples/request_window_far_future.json | python3 -m json.tool
```

## 6. 目录结构

```
app/
  simulator.py   # 纯 Python 核验引擎（门窗排程、周期状态检测、误期快照）
  schemas.py     # Pydantic 请求模型、别名与语义校验
  main.py        # FastAPI 路由 /health /docs /api/v1/verify
tests/
  test_simulator.py   # 手算边界用例
  test_crosscheck.py  # 120 组随机配置 × 5 偏差，与独立逐拍 FIFO 仿真器对照
  test_api.py         # HTTP/校验/响应结构测试
  test_window.py      # 窗口跟踪：半开区间/零耗时/启动瞬态/亿级周期/失败不回窗口
  tick_oracle.py      # 独立写法的逐拍参照仿真器
examples/        # 可直接 curl 的请求（含两个窗口示例）与 try.sh
Dockerfile
docker-compose.yml
requirements.txt
```

## 7. 本地开发与自测

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
pip install pytest httpx          # 仅自测需要
uvicorn app.main:app --port 8000  # 然后 bash examples/try.sh
python -m pytest tests/ -q
```

### 实测结果（交付前）

- `python -m pytest tests/ -q`：**174 passed**（原 153 + 新增 `tests/test_window.py` 21）。
  - 原有 153 个用例全部保持通过：手算语义、120 组随机配置 × 5 偏差与独立逐拍
    仿真器交叉验证、API/校验/别名；
  - 新增窗口用例覆盖：半开区间四类边界、零耗时按起发归窗、开头已在发给完整区间、
    二跳本地钟差换算、“入队周期≠发帧周期”、启动空队列瞬态（含一个周期 0 起发 4 µs
    而稳态倒推会得 5 µs 的回归例）、负时间窗不捏造启动前发送、`1e8` 周期精确值与
    `<1 s` 恒定耗时、两个路由、各类字段别名、`>2T`/非法跳 `422`、
    失败时响应与无窗口请求逐字段相等。
  - 另跑了 900+ 组随机配置，把窗口条目与独立逐拍 oracle 在最远 200 周期内逐条核对
    （时刻 + 不重不漏），全部一致。
- 已用同一 `requirements.txt` 在 Python 3.11 虚拟环境按 Dockerfile 的启动命令
  （`uvicorn app.main:app --host 0.0.0.0 --port 8000`）实启服务，
  并跑通更新后的 `examples/try.sh`（真实 HTTP 200）：
  - 原三个示例结论不变（41 偏差全 pass；阈值 −20..15 pass / 16..20 miss；
    积压首误为 3 号帧/第 3 周期，迟 40 µs）；
  - `request_window_capture.json`：`[130,1200)` 一跳本地窗返回 **5** 条，
    `[120,210)` 的 cam-left 在窗口开头已在发仍带完整区间，
    `[1120,1210)` 跨过不含终点 1200 仍列入；
  - `request_window_far_future.json`：第 **100000001/100000002** 周期
    （1 基）4 条二跳发送时刻与周期平移手算一致；整请求（含 41 偏差核验）
    实测约 **0.1–0.2 s**，窗口部分约 **0.3 ms**，不随 `K` 增长；
  - 误期配置带 `window` 调用时返回与不带窗口完全相同的 JSON，无 `window` 键。
- `docker-compose.yml` 已通过 YAML 解析检查；未新增任何依赖。

## 8. 关键建模假设（如与现场口径不同，改 `app/simulator.py` 即可）

1. `deadline_us` 未传时取 T（从本帧入队起一个周期）；若现场“时限”另有固定值，显式传入即可。
2. 门窗 `close_us` 允许等于 `period_us`（在周期边界关门，不算跨周期）；`open=0,close=T`
   因窗长等于周期会被拒绝（违反“短于周期”）。
3. 门窗内剩余时间不足以发完整帧时不起发、不支持分片/抢占，等下一周期门窗。
4. 偏差 δ 指同一物理瞬间 `clock2 − clock1`，全程固定；评估区间内每个整数 δ 独立从空队列推演。
5. 耗时允许 0 µs（边界友好）；真实正值帧不受影响。

## 9. 待完成项 / 后续可选增强

- **本环境仍没有 Docker CLI/守护进程**（非特权容器、`CapEff=0`、user namespace
  被禁），所以 `docker compose up --build` 无法在此处真正执行；已用
  `requirements.txt` 的锁定版本在 Python 3.11 虚拟环境按 Dockerfile 的同一条
  uvicorn 启动命令实启并跑通全部 HTTP 自测，Compose 文件也通过 YAML 解析。
  需在装有 Docker 的交付环境执行一次 `docker compose up --build` 做最终确认。
- 窗口响应为兼容不同对接方，在规范字段外额外挂了若干**同义键**
  （`start_us/start_local_us/start_at`、`period_no/period_index`、
  `transmissions/items/entries/...`、顶层 `window/window_schedule/...`）；
  若对接契约要求“严格不多字段”，可在 `app/main.py::_attach_window_aliases`
  与 `app/simulator.py::build_window_entry` 收敛到唯一一组键。
- 目前门窗为“每跳每周期一扇”，与题意一致；若现网 GCL 每跳有多扇门，可把
  `GateWindow` 扩成列表，排程函数已按“寻找最早可行窗”实现，扩展直接。
- 可按需增加批量核验、历史结果存储、按现网 GCL/拓扑自动生成请求等能力。
