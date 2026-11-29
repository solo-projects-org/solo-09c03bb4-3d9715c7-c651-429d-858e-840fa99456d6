# 街坊底图离线精简与沿街台账对照服务（FastAPI + Shapely）

普查队用的离线工具，包含两个接口：

1. **底图精简**（`/simplify`）：在**只删共边点、两侧同步、外轮廓和共边关系不变、无缝无重叠**
   的前提下压缩顶点数，并保证：

   - 门牌校核点始终留在**原街坊内部**；
   - 每个街坊精简后面积与原图之差不超过给定上限（平方米）；
   - 顶点按环计数，闭合点只算一次；
   - 达到整图顶点预算即返回精简 GeoJSON；达不到则返回 HTTP 409，
     报告当前点数、超出预算数和每个剩余候选被卡住的具体限制。

2. **沿街台账对照**（`/locate`）：接收现有格式的米制街坊 GeoJSON 和一条有向米制
   LineString，把仅记录里程与左右侧的普查台账归到具体街坊号，返回覆盖全程的
   里程区间和每段左右街坊号。

服务无状态、无外部依赖，镜像构建完成后可完全离线运行。

## 目录结构

```
app/
  main.py        FastAPI 入口（/health、/simplify、/locate）
  models.py      请求模型（Pydantic）
  simplify.py    精简核心：共边链构建、贪心删点、约束校验、拓扑自检
  locate.py      台账对照核心：边界事件切分、弧长里程、左右街坊判定
tests/           pytest 测试（58 个用例）
examples/
  request.json                 精简接口可直接试跑的请求样例
  try_request.sh               精简接口 curl 试跑脚本
  locate_request.json          台账对照综合路线样例（图外/穿街坊/共边折返）
  locate_backtrack_request.json 共边折返专项样例
  try_locate.sh                台账对照 curl 试跑脚本（含 422 无效输入）
Dockerfile
docker-compose.yml
requirements.txt
```

## 启动

```bash
docker compose up -d --build
# 文档（离线可用 Swagger UI）
open http://127.0.0.1:8000/docs
```

不用 Docker 时：

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## 试跑

```bash
./examples/try_request.sh
# 或手动：
curl -sS -X POST http://127.0.0.1:8000/simplify \
  -H "Content-Type: application/json" \
  --data-binary @examples/request.json | python3 -m json.tool
```

## 沿街台账对照（/locate）

```bash
./examples/try_locate.sh
# 或手动：
curl -sS -X POST http://127.0.0.1:8000/locate \
  -H "Content-Type: application/json" \
  --data-binary @examples/locate_request.json | python3 -m json.tool
```

请求字段：

| 字段 | 说明 |
| --- | --- |
| `blocks` | 街坊 FeatureCollection，米制坐标，无洞 Polygon，无缝不重叠（与 `/simplify` 同格式） |
| `route` | 有向米制 LineString 几何对象，也接受 Feature 包裹的 LineString |
| `block_id_field` | 街坊 properties 中的标识字段名，默认 `block_id` |

响应（`200`）：

```json
{
  "length_m": 27.5,
  "units": "meters",
  "segments": [
    {"from_m": 0.0, "to_m": 2.0, "left_block": null, "right_block": null},
    {"from_m": 2.0, "to_m": 12.0, "left_block": "L", "right_block": "L"},
    {"from_m": 12.0, "to_m": 15.0, "left_block": "M", "right_block": "L"}
  ]
}
```

对照规则（与台账口径逐条对应）：

- 里程自起点按**经过次序累计**；折返的路段另计，同一条共边反向走时**左右互换**；
- 区间为半开区间 `[from_m, to_m)`：**分界里程归后一段**，全程终点并入末段，
  相邻区间首尾相接、无缝无重叠地覆盖全程；
- 线在街坊**内部**时左右同号；沿**共边**走时左右各标紧贴路线的街坊，
  窄街坊按真实邻接标记、不会被跳过；
- 哪一侧在图外（整图并集之外），该侧留空（`null`）；
- 只保留正长度区间，并**合并左右归属相同的相邻区间**；
- 里程单位为米，输出保留 3 位小数（毫米）。

无效输入（街坊数据无效、面重叠、路线无有效线段、非 LineString、坐标非有限数等）
返回 `422`，body 为 `{"error": "中文原因"}`。

### 台账对照算法要点

1. **边界事件切分**：取全部街坊边界的并集与路线求交，交点及重叠端点投影为弧长里程，
   连同起终点排序去重，事件之间路线与各街坊的拓扑关系恒定，只需在区间中点判一次。
2. **中点分类**：中点严格在某街坊内则左右同号；落在边界上时取路线前进方向的左右法向
   各打一个短探针，命中的街坊即为该侧邻接面。
3. **窄街坊保护**：探针长度取各邻接街坊“到非邻接边最小净距”的一半，
   保证探针不会跨过窄街坊落到更外侧的面。
4. **方向即左右**：切向量随路线方向变化，折返与反向共边天然得到互换后的左右归属。
5. **输出整理**：剔除零长度/舍入塌缩区间，合并相邻同归属区间，里程按弧长累计到毫米。

## 请求字段

| 字段 | 说明 |
| --- | --- |
| `blocks` | 街坊 FeatureCollection，米制坐标，无洞 Polygon，共边顶点精确对齐 |
| `doorplates` | 可选，门牌 Point FeatureCollection，properties 中带所属街坊标识 |
| `area_tolerance_by_block` | 各街坊面积误差上限（m²），key 为街坊标识字符串 |
| `default_area_tolerance` | 逐街坊字典缺省时的默认上限；两者至少提供一个 |
| `vertex_budget` | 正整数，整图顶点预算（按环计、闭合点只算一次） |
| `block_id_field` / `point_id_field` / `point_block_id_field` | 标识字段名，默认均为 `block_id` / `point_id` / `block_id` |

## 响应

- `200`：`status="achieved"`，返回 `geojson`（精简后 FeatureCollection）与 `report`；
- `409`：`status="budget_not_reached"`，同样返回当前最优 `geojson`，
  并在 `report.blockage` 中给出 `excess_vertices`、按原因汇总的 `reason_summary`、
  每个候选的阻塞明细，以及受外轮廓/交汇点保护的 `protected_endpoints`；
- `422`：输入不满足前置条件（含洞、非 Polygon、面重叠、门牌不在原街坊内、缺容差等）。

阻塞原因码：`area_limit`（面积误差超限）、`doorplate_inside_triangle`
（门牌落在删除三角形内）、`chain_endpoint`（共边链端点，接外轮廓/交汇点，受保护）、
`ring_too_small`（再删环就退化）。

## 算法要点

1. **共边链构建**：按无向段统计出现次数，出现两次的段为共边；在共边子图中按顶点度数
   拆成极大折线链，度 ≥3 的多街坊交汇点和度 1 的链端点都不可删。
2. **双向循环链表**：每个街坊环一个链表，共边链的每个顶点持有两侧各一个节点；
   删点时两侧链表同步断链，因此永远不会产生缝或重叠。
3. **每轮重建最小堆贪心**：候选代价为删除三角形面积（面积扰动最小优先）。
   每轮按当前最新状态重建堆，删掉一个点后其邻居的三角形会变化，下一轮重新评估；
   一个候选本轮删不掉不影响其它候选继续尝试，整轮无删点才判定卡死。
4. **三重可行性闸**：① 面积——用有向面积两倍量增量精确累计，两侧各自不超限；
   ② 门牌——删除三角形覆盖到任一侧门牌即拒绝；③ 拓扑——链端点/交汇点/环退化保护。
5. **输出前 Shapely 自检**：环有效、面积逐街坊达标、门牌严格在原街坊内、
   两两无面积重叠、新旧整图并集对称差近似 0（无缝）、外轮廓段集合逐段相等、
   共边新段仍被两侧各持有一次。任一不过都会在 `report.checks` 中暴露。

## 测试

```bash
pip install pytest httpx
pytest -q
```

精简接口覆盖：共边两侧同步删点、预算精确达标/未达标、面积容差阻塞、门牌单点阻塞与
“其它边继续尝试”、外轮廓段保持、无缝无重叠自检、三街坊交汇点保护、
两条独立共边链、混合环朝向、422/409/200 接口语义。

台账对照覆盖：街坊内部左右同号、共边左右分号、反向左右互换、共边折返里程另计、
穿街坊按边界切分、图外侧留空、极窄街坊不跳过、四岔交汇点切换、
同归属相邻区间合并、连续重复点折叠、Feature 包裹路线、自定义标识字段、
区间无缝覆盖全程，以及空街坊/重叠面/零长度路线/错几何类型等 422 语义。

## 已知边界

- 仅接受无洞 Polygon（题面前提）；MultiPolygon、带洞几何在入口被拒绝。
- 共边顶点需精确对齐（题面前提）；不对齐会在链构建或面积一致性校验时报 422。
- 闭合共边环在“无洞简单多边形”划分下拓扑上不出现，代码保留该分支但无对应输入形态。
- `/locate` 仅接受单条 LineString（可由 Feature 包裹）；MultiLineString 在入口被拒绝。
- 街坊需无缝不重叠：重叠面返回 422；街坊之间的空隙按“图外”处理，对应侧留空。
