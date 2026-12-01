# 白籽烘房·香草失水率上线约束

基础设施 / 数据库 · PostgreSQL NOT VALID 分阶段约束验证 · 小型纯后端服务

白籽烘房 6 人称量组记录香草在低温干燥前后的重量。旧称存在少量反录和读数误差，班长要在仍接收新数据时给数据库加质量界限。历史记录需要逐条留痕更正，整个班次不能因一行坏数据停摆。质量岗接收分阶段验证和能否划入正式账簿的交接记录。

## 模块

1. 香草称重历史清册
2. 新入账约束试写
3. 历史修订与逐阶段验证
4. 质量岗上线交接
5. 烘房仓库发料与托盘台账（见下）

## 烘房仓库发料规则

仓库按试跑验合格的托盘烘后重量发料，所有写操作在单事务内完成，托盘行用 `FOR UPDATE` 锁定、托盘占用由唯一约束兜底：

| 规则 | 实现 |
|---|---|
| 按合格烘后重量整盘发料 | `wh_pallets.dry_weight_g` 为入库唯一计量，整盘扣料 |
| 同批称重重复入库不重复入账 | 自然键 `(batch_id, code)` 唯一，重跑编号进入 `duplicates` 跳过 |
| 领料单可跨批，配齐才整单扣料 | 任一批次撤回/未知/缺料则整单 `rejected`，不写台账、托盘状态不变 |
| 多单并发不超领，不争料照常办 | 批次托盘行锁 + `wh_allocations.pallet_id` 唯一约束，锁冲突自动重试 |
| 质检撤回后未扣料单禁用该批 | 未扣托盘转 `recalled`；已扣托盘保留 `allocated` 并可溯源原单 |
| 原单重试不重复扣料 | `client_token` 唯一，重复提交直接返回原领料结果（含被拒单） |

### 仓库接口（写接口需 operator/admin）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/warehouse/inbound` | 按批入库托盘（试跑合格烘后重量），同批同编号重跑幂等 |
| GET | `/api/warehouse/pallets` | 托盘清单，可按 `batch_id`、`status` 过滤 |
| GET | `/api/warehouse/pallets/{id}` | 托盘详情；已扣料时返回原领料单来源 |
| POST | `/api/warehouse/requisitions` | 提交领料单，携带 `client_token` 实现幂等重试 |
| GET | `/api/warehouse/requisitions/{id}` | 查询领料结果（allocated/rejected 及失败原因） |
| GET | `/api/warehouse/requisitions/by-token/{token}` | 按幂等键查回原领料结果 |
| POST | `/api/warehouse/batches/{batch_id}/recall` | 质检撤回一批，已扣托盘保留来源 |

领料单请求示例：

```json
{
  "client_token": "line-A-20261201-001",
  "note": "早班 A 线",
  "lines": [
    {"batch_id": "B-2026-11", "requested_g": 12000},
    {"batch_id": "B-2026-12", "requested_g": 8000}
  ]
}
```

## 核心机制

真实 PostgreSQL 临时表添加 CHECK NOT VALID，试写检查新记录，再逐步修订并尝试 VALIDATE CONSTRAINT。Python 用精确整数重算失水界限及失败清单。

模拟单张称重账簿；失水百分比条件按每千分整数处理。每项试验的数据库对象随会话结束清理，证据保留。

## 启动

```bash
cp .env.example .env
docker compose up --build -d --wait
docker compose exec -T backend python -m scripts.seed_demo
```

API 网关 `http://127.0.0.1:18276`。直接后端端口为 `19276`，数据库端口为 `17776`。
查看 `/health`、`/api/profile` 和 `/openapi.json`。各端口默认仅监听本地回环地址。

| 服务 | 职责 |
|---|---|
| gateway | NGINX API 反向代理 |
| backend | Python 3.11、FastAPI、Pydantic、SQLAlchemy |
| worker | SQL 持久队列、业务执行和运行证据 |
| db | PostgreSQL 16 / 输入、任务、证据和审计 |
| redis | Worker 心跳与依赖健康 |

## 演示权限

三个账户共用本地演示密码 `Xuzhe-lab-2026`。关闭 `SEED_DEMO` 后启动时跳过演示种子。
如需接入其他客户端，使用实际配置覆盖示例签名密钥及数据库口令。

| 账户 | 能力 |
|---|---|
| `viewer@demo.local` | 读取输入、任务和下载已完成证据 |
| `operator@demo.local` | 读取并提交输入和执行任务 |
| `admin@demo.local` | 以上权限及读取审计记录 |

## 业务交班剧本

1. 访问 `http://127.0.0.1:18276/health`，确认数据库与 worker 就绪。
2. POST `/api/auth/login` 取得操作员 JWT。随后的鉴权请求使用 `Authorization: Bearer <access_token>`。
3. GET `/api/batches` 获取交班样本 ID，再 GET `/api/batches/{id}` 读取输入和校验和。
4. POST `/api/batches` 保存这次交班快照，请求示例如下。
5. POST `/api/runs` 携带 `{"input_id":"<新批次 ID>"}` 创建后台执行。
6. GET `/api/runs/{id}` 直到状态为 `succeeded`。先记录 H-1、H-3 的历史越界，试写 N-1 和 N-2，再复核补正后约束已生效并导出上线记录。
7. GET `/api/runs/{id}/export` 下载 JSON。管理员可以从 `/api/audit` 查到创建、排队和完成记录。

```json
{
  "label": "交班验证",
  "data": {
    "minimum_loss_per_mille": 100,
    "maximum_loss_per_mille": 400,
    "history": [
      {
        "code": "H-1",
        "in_grams": 1000,
        "out_grams": 950
      },
      {
        "code": "H-2",
        "in_grams": 1200,
        "out_grams": 800
      },
      {
        "code": "H-3",
        "in_grams": 1000,
        "out_grams": 500
      }
    ],
    "arrivals": [
      {
        "code": "N-1",
        "in_grams": 1500,
        "out_grams": 1350
      },
      {
        "code": "N-2",
        "in_grams": 1000,
        "out_grams": 1001
      }
    ],
    "repairs": [
      {
        "code": "H-1",
        "in_grams": 1000,
        "out_grams": 900
      },
      {
        "code": "H-3",
        "in_grams": 1000,
        "out_grams": 600
      }
    ]
  }
}
```

## 目录与配置

- `backend/src/domain/` 包含业务规格、输入、样本和机制实现。
- `backend/src/routes/`、`services/`、`repositories/` 对应接口、执行和存取。
- `backend/src/models.py` 定义用户、批次、任务、运行证据与审计表。
- `backend/src/constants.py` 和 OpenAPI 定义角色与运行状态。任务状态依次为 queued、running、succeeded 或 failed。
- `.env.example` 包含回环端口、数据库驱动、Redis 地址、JWT 与 seed 配置。
- 开发时可以用 `docker compose up -d --build backend worker` 单独迭代 Python 服务。BI 或其他下游可读取导出的 JSON。
- 停止并清除本次演示数据使用 `docker compose down -v --remove-orphans`。

## 许可证

本批项目使用 MIT License，见 LICENSE。
