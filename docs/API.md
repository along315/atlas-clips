# HTTP 接口索引

以下列表从应用路由生成。参数、请求结构和响应类型请导入 [OpenAPI 文档](openapi.json)。接口按会话授权，未登录返回 401，无操作权限时返回 403。浏览器修改请求须来自允许的来源，凭据不要放入 URL。

| 方法 | 路径 | 处理说明 |
|---|---|---|
| GET | `/health` | 无参数，检查数据库连通性后返回状态字典，数据库异常使探针失败 |
| POST | `/api/auth/login` | 校验 Login、Request 来源和 Session，给 Response 设置 Cookie，返回身份字典，失败抛 401 或 429 |
| POST | `/api/auth/logout` | 从 Request 读取令牌，在 Session 和 Response 同时撤销，返回状态字典，数据库异常回滚 |
| GET | `/api/auth/me` | 返回 Actor 身份字典，身份缺失由依赖抛 401 |
| GET | `/api/audit` | 按 Actor 店铺从 Session 分页读取审计，整数 limit 和 offset 限制范围，可选追踪串筛选；返回字典，越权或参数无效抛 HTTPException |
| GET | `/ready` | 接收 Request，仅返回包含 ready 布尔值的 JSONResponse，未就绪为 503，无预期异常 |
| GET | `/api/admin/readiness` | 按 Request 与已认证管理员 me（Actor）实时核验本店，返回字典，未登录或越权由依赖抛 HTTPException |
| GET | `/api/sample` | 向有权限的 me:Actor 返回固定合成原片 Response，资源缺失抛 503 |
| GET | `/api/sample/subtitles` | 为 me:Actor 返回对应样本字幕字典，文件不可用时抛 503 |
| GET | `/api/jobs` | 按 limit:int 和 offset:int 在 session:Session 分页读取 me:Actor 所属店铺，返回摘要字典，配置错误抛 503 |
| POST | `/api/jobs` | 核对 request:Request 和 form:FormData，按 me:Actor 写入 session:Session，返回任务字典，格式或配置异常抛 4xx/503 |
| GET | `/api/jobs/{job_id}` | 按 job_id:str、me:Actor、session:Session 返回任务详情字典，未知或跨店抛 404 |
| POST | `/api/jobs/{job_id}/retry` | 在 session:Session 为 me:Actor 恢复失败的 job_id:str，返回详情，状态冲突或缺源抛 409 |
| POST | `/api/jobs/{job_id}/metrics` | 在 session:Session 保存 me:Actor 对 job_id:str 的 values:Metrics 实测值，返回详情，空指标抛 422 |
| GET | `/api/jobs/{job_id}/events` | 按 request:Request、job_id:str、after:int、last:str 为 me:Actor 返回 StreamingResponse，越权或非法游标抛 4xx |
| POST | `/api/jobs/{job_id}/clips/{clip_id}/publish` | 验证 me:Actor 选择的 job_id:str 和 clip_id:str，将 form:FormData 成片经 session:Session 去重投递，返回回执，异常抛 4xx/5xx |
| POST | `/api/jobs/{job_id}/feedback` | 按 job_id:str 将 me:Actor 选用的转写经 session:Session 分批送待审，返回回执字典，空文本或失败抛 4xx/5xx |
