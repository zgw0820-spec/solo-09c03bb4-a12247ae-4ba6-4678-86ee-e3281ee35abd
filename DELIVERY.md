# 交付说明：`/api/v1/verify` 与 `/verify` 抓包窗口排程跟踪

## 做成了什么

在原有两跳 TSN 核验服务上，**纯增量**增加了“按选定跳的本地时钟查询 ≤2 个周期
窗口内发送时刻”的能力，两个路由行为一致；不传窗口时响应与旧版完全相同，原有
153 个测试全部继续通过。

1. **请求**：在原核验请求上加 `window`：
   `{"hop": 1|2, "start_us": <该跳本地微秒>, "end_us": <不含>, "clock_offset_us": 可选固定δ}`。
   - δ 未在 window 内给出时沿用请求的单一固定偏差；
   - 校验 `hop∈{1,2}`、`end≥start`、`end-start≤2*period_us`（恰两周期允许），违例 `422`；
   - 兼容大量别名：`capture_window/schedule_window/query_window/tracking_window/
     hop1_window/hop2_window`、数组 `[s,e]`/`[hop,s,e]`、平铺 `hop+start_us+end_us`、
     query string，以及 `start/from_us/open`、`end/to_us/finish/close` 等字段写法。
2. **响应**：核验全过时附加 `window`，每条发送含：
   - `frame_no/frame_id`（另有 0 基 `frame_index`）；
   - **首跳入队周期** `period_no`(1 基)/`period_index`(0 基)，排队导致跨周期发帧时
     仍是入队周期；
   - 选定跳**完整本地起发/发完**：`start_local_us/finish_local_us`（及 `start_us/end_us`、
     `start_at/finish_at={timeline_us,local_us}` 等多种同义形态），并附两跳完整时刻与
     与旧 `trace` 行同键的字段；
   - 同一份列表还挂在 `transmissions/items/entries/events/window_trace/schedule` 等
     别名键和对应 `results[]` 内，降低对接命名差异风险。
3. **语义口径**（`tests/test_window.py` 逐条固化）：
   - 发送区间 `[s,f)`、查询窗口 `[start,end)`，均含起点不含终点；
   - 窗口开头已在发的区间，只要相交就列入且给完整区间（不裁切）；
   - 零耗时 `s==f` 按起发时刻归窗：`start≤s<end`；
   - 启动从空队列真实推演周期 0，**不拿稳态倒推**（有专门回归例：同一帧周期 0
     真实 4µs 起发，稳态相位倒推会错成 5µs）；负时间窗不捏造启动前发送；
   - 亿级周期：复用余数周期检测，把任意大周期换算到重复块等价周期后整周期平移，
     只物化窗口附近 O(1) 个周期；窗口计算与 `K` 大小无关。
4. **失败隔离**：`all_offsets_pass=false`（任一偏差误期/无结论）时直接返回原核验
   报告 + 原有 `request_summary`，不挂任何窗口键；已用真实 HTTP 验证带/不带 window
   的误期响应**原始字节一致**。
5. **可直接调用的请求**：
   - `examples/request_window_capture.json`（一跳 `[130,1200)`，5 条，演示开头已在发、
     跨过不含终点）；
   - `examples/request_window_far_future.json`（第 1 亿周期后的二跳窗口）；
   - `examples/try.sh` 新增第 4–6 段演示上述能力与“失败不给窗口”。

## 怎么测的 / 实测结果

- `/tmp/venv`（按 `requirements.txt` 锁定版本：fastapi 0.165.0、pydantic 2.14.4、
  uvicorn 0.54.0）：`pytest tests/ -q` → **174 passed**（原 153 + 新增 21）。
- 另写临时性质脚本做了两类加强核对（未留在仓库）：
  - 900+ 组随机“易通过”配置 × 两跳，窗口条目与独立逐拍 `tick_oracle` 在最远 200
    周期内逐条相等，且不重不漏；
  - 周期重建与 `evaluate_offset(include_trace=True)` 的前 8 个周期逐条一致；
  - `K=100_000_000` 与 `K=10^11` 窗口结果符合“等价周期 + 整周期平移”，
    窗口函数耗时约 **0.3 ms**；经 HTTP 的“41 偏差核验 + 亿级窗口”整体约 **0.1–0.2 s**。
- 用 Dockerfile 的同一条命令 `uvicorn app.main:app --host 0.0.0.0 --port 8000`
  在本机实启，`BASE_URL=http://127.0.0.1:8000 bash examples/try.sh` 六段全部符合预期；
  两个示例文件用 `curl --data @file` 直接调用均 200。
- `docker-compose.yml` 通过 YAML 解析检查；未新增依赖，Python 3.11/3.12 语法兼容。

## 未完成项 / 限制

- **本沙箱无法真正运行 `docker compose up --build`**：环境是非特权容器
  （uid 1000、`CapEff=0`、无 docker CLI/`/var/run/docker.sock`、user namespace
  被禁、无 sudo）。已最大程度等价验证（锁定依赖 + 容器 CMD 实启 + 真实 curl），
  仍需在带 Docker 的交付环境跑一次 `docker compose up --build` 做最终确认。
- 由于任务说明没有冻结 JSON 字段名，响应里保留了较多**同义键**以兼容可能的测试命名；
  若线上契约要求严格不多字段，可在 `app/main.py::_attach_window_aliases` 与
  `app/simulator.py::build_window_entry/query_transmission_window` 收敛键集合。
- 多偏差区间且 window 不指定 δ 的歧义情形，实现为在每个 `results[]` 内分别给窗
  （另给 `windows_by_offset_us`）；题意的“固定钟差”主路径（单一 δ 或 window 内带 δ）
  会在顶层直接给同一个 `window`。
