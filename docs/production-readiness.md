# Infrastructure Assistant: production và BYOK

Ngày rà soát: 2026-11-30. Đây là kết quả kiểm tra code và thiết kế đề xuất,
không phải danh sách các chức năng production đã triển khai. Sản phẩm đích là
Infrastructure Assistant phục vụ nhiều khách hàng; multi-agent engine là một
phân hệ của sản phẩm. Người dùng muốn hỗ trợ key LLM riêng (BYOK) về sau.

## Hiện trạng đã kiểm tra

| Phần | Đang có | Còn thiếu |
| --- | --- | --- |
| Langfuse | Adapter tùy chọn, gửi metadata khi run kết thúc | Chưa bật trong `.env` hiện tại; chưa có spans cho từng agent/LLM/tool, token usage, prompt/model versions |
| Operational telemetry | Log lỗi cơ bản | Chưa có instrumentation OTel toàn app, Prometheus metrics hay dashboard/alert |
| Guardrails | Kiểm tra input/schema, catalog, giới hạn sửa; Bedrock input guardrail tùy chọn | Chưa có policy engine theo tenant, tool authorization và sandbox production; catalog không thay thế các phần này |
| Artifacts | Source, graph, Draw.io, manifest/hash và báo cáo lưu trong payload SQLite của run | Chưa có object store, download theo quyền người dùng, retention/backup lifecycle |
| Project revisions | API project lưu snapshot bất biến, parent/hash, source/topology diff và kiểm tra stale revision | Generation chưa được gắn tự động vào cùng project history; chưa có restore endpoint/UI hoặc Git integration |
| Rollback | Đọc/xuất lại revision cũ | Chưa có thao tác restore thành revision mới; chưa có AWS apply hoặc rollback tài nguyên |
| Chat | Studio có conversation riêng lưu SQLite, intent router, child runs và attachments; core giữ API run cũ | Chưa có danh sách chat server-side theo user/tenant, tìm kiếm hoặc retention/delete workflow |
| Job recovery | ThreadPoolExecutor; khi restart, submit lại run chưa hoàn thành với frozen requirements nếu có | Chưa có durable queue/lease, checkpoint từng tool/node, hủy job hoặc giữ chính xác toàn bộ budget khi resume |
| Provider keys | Một provider/model dùng chung, đọc key từ môi trường server | Chưa có BYOK theo user/workspace, secret encryption, rotation/revocation hoặc quota theo khách hàng |
| Authentication | Bearer token chung tùy chọn, origin/Host policies cho local | Chưa có danh tính, membership/RBAC, tenant isolation hoặc audit thương mại |
| Gradual rollout | Chưa có | Feature flags/cohort, release gates và rollback release; chi tiết rollout chưa được chốt |

`telemetry.py` tạo rồi kết thúc một observation tại thời điểm tổng kết run. Thời
gian trong metadata có ý nghĩa, nhưng duration của observation đó không đại diện
cho toàn bộ thời gian chạy. Các stage hiện là danh sách mốc thời gian cộng dồn,
không phải nested spans theo agent. Không coi adapter này là full agent tracing.

`run_version` là số phiên bản dùng chống ghi đè đồng thời; nó không phải revision
Terraform. Project API hiện dùng owner `local`, chưa phải xác thực nhiều người dùng.
Trạng thái guardrail/rollout cụ thể chưa được người dùng chọn; thiết kế dưới đây
giữ cả hai trách nhiệm và không coi chúng là đã hoàn thành.

## Dữ liệu local hiện được lưu ở đâu

SQLite ở đường dẫn `IAC_DATABASE` hoặc default của entry point:
core `.iac-agent/runs.sqlite`; Studio chạy từ `app/backend` mặc định dùng
`app/.iac-agent/runs.sqlite`.

| Table | Nội dung |
| --- | --- |
| `runs` | JSON chứa yêu cầu, answers, messages, status/stage, run/job version, requirements/DoD, reports, errors và nội dung artifacts |
| `idempotency` | Scope/key, request hash và response của các lệnh tạo, trả lời, chat |
| `assistant_conversations` | Hội thoại Studio độc lập, active child/run history, project reference, message cursor, route diagnostics và turn lease |
| `assistant_commands` | Request hash và trạng thái replay của create/message ở tầng Studio |
| `projects` | Tên, owner local và revision hiện tại |
| `project_revisions` | Snapshot source/inspection, parent/hash, thời gian, source/topology diffs |
| `project_commands` | Idempotency cho import và sửa project |
| `monthly_cost_estimates` | Các kịch bản sử dụng/chi phí bất biến, gắn run và source hash |

ZIP được tạo từ dữ liệu đã lưu khi tải; chưa có bucket artifact production.
Frontend chỉ giữ danh sách tối đa 20 chat gần đây, prompt và active run ID trong
localStorage. Nội dung hội thoại đầy đủ ở SQLite. Đổi trình duyệt hiện chưa có
cơ chế liệt kê lại toàn bộ chat từ server theo tài khoản.

Studio đã có lát cắt orchestration local: tư vấn/hỏi lại, đọc Terraform, chi phí và
ủy quyền generation cho engine hiện tại. Lease của turn không phải durable queue;
turn bị gián đoạn được báo lỗi thay vì tự chạy lại một external call chưa rõ kết quả.
Xem [module và kiểm thử assistant](../../app/docs/assistant-orchestration.md).

## Kiến trúc đích đề xuất

Giữ một backend theo module và các worker dùng chung codebase, triển khai tách
process khi cần. Tránh tạo một microservice cho mỗi agent.

```mermaid
flowchart TD
  UI[Web: chat, project, settings] --> API[API: identity, authorization, conversation]
  API --> DB[(PostgreSQL: business data)]
  API --> JOBS[Durable jobs]
  JOBS --> WORKER[Workers: agent engine and tools]
  WORKER --> DB
  WORKER --> OBJECTS[(Private artifact store)]
  WORKER --> KEYS[Credential resolver and encrypted secret store]
  KEYS --> LLM[DeepSeek / Gemini / supported providers]
  API --> OBS[OTel instrumentation and Collector]
  WORKER --> OBS
  OBS --> LF[Langfuse: LLM and agent traces]
  OBS --> METRICS[Prometheus-compatible metrics and alerts]
  OBS --> LOGS[Operational log / trace backend]
```

Đây là topology thiết kế, chưa có deployment manifest/collector hoặc dịch vụ mới
được tạo bởi lần rà soát này. Redis không phải mặc định bắt buộc; chọn một cơ chế
durable jobs có claim/lease, heartbeat, retry, cancellation và idempotency rõ ràng.

### Phân chia dữ liệu production

| Nhóm | Dữ liệu chính |
| --- | --- |
| Identity | `users`, `workspaces`, `memberships`, roles |
| Hội thoại | `conversations`, append-only `messages`, attachments gắn revision, decisions/clarifications |
| Hạ tầng | `projects`, immutable `project_revisions`, changesets, topology refs |
| Thực thi | `runs`, `run_steps`, tool executions, checkpoints, retry/token/time budgets |
| Artifacts | Object key/version, source/content hash, owner, size, media type, retention và validation evidence |
| Provider | `provider_connections`, provider/model settings, encrypted secret reference/version và trạng thái kết nối |
| Chi phí | LLM `usage_events`/ledger, quotas/entitlements và infrastructure `cost_estimates` riêng biệt |
| Vận hành | Audit events, release/model/prompt versions và feature assignments |

Mọi tài nguyên khách hàng phải có tenant/workspace scope và kiểm tra quyền server-side,
bao gồm download, chat, costs, traces, jobs và idempotency. Chỉ biết một run ID
không cấp quyền đọc. Kiểm thử ngăn truy cập chéo tenant phải có ở API, repository
và worker. PostgreSQL row-level security có thể thêm như lớp bảo vệ bổ sung;
không thay thế việc truyền authenticated tenant context và kiểm tra membership.

PostgreSQL lưu metadata và trạng thái nghiệp vụ; source/artifacts lớn nằm trong
private object storage với immutable keys/version, content hashes và download
URL có hạn dùng sau kiểm tra quyền. Database lưu refs, không lưu một JSON khổng lồ
cho mọi thứ. Cần migrations, backup cả DB/object store và thực tập restore.

Hội thoại phải tồn tại độc lập với một generation run. Một conversation có thể
có nhiều yêu cầu, lựa chọn kiến trúc và revision; tóm tắt context cho model không
được ghi đè lịch sử gốc. Quy định retention, xóa dữ liệu và quyền xem nội dung
phải được thể hiện trong sản phẩm trước khi nhận dữ liệu khách hàng.

## Observability

- **Langfuse:** một trace theo task/run; observations cho intake, thiết kế, mỗi
  lần gọi model, retrieval/MCP, tool, validation và repair. Gắn model/provider,
  prompt version, attempt, input/output artifact refs, tokens và latency khi có.
  Trace các hành động và evidence; không yêu cầu hay lưu hidden chain-of-thought.
- **OpenTelemetry:** correlation từ request API qua job sang worker, DB và tools;
  dùng cùng trace/run/conversation IDs. OTel là lớp instrumentation/export,
  còn Langfuse, metrics và log backends có các vai trò lưu trữ/hiển thị khác nhau.
- **Prometheus-compatible metrics:** request rate/errors/latency, queue age,
  active jobs, timeouts, model retries, token usage, verifier/repair outcomes,
  tool latency và lỗi DB/storage; dashboard và alert gắn với mục tiêu vận hành.
- **Privacy:** redaction trước export; mặc định chỉ metadata và artifact refs.
  Raw prompt/output cần policy/consent và retention phù hợp. Không có API keys,
  Authorization headers, raw secret-bearing bodies hoặc private source trong logs.
  Tránh user/run ID làm label metrics có cardinality không giới hạn.
- **Usage ledger:** số liệu tính phí/giới hạn lưu trong DB có idempotency. Langfuse
  hoặc metrics không phải sổ cái thanh toán. Provider usage thực và ước lượng phải
  được phân biệt, kể cả khi model request timeout hoặc mất exporter.

Langfuse hiện hỗ trợ trace ingestion; không gửi operational metrics/logs vào đó
rồi coi là đã lưu được. Dùng SDK/instrumentation phù hợp để tránh một model call
bị đếm hai lần. Việc exporter lỗi không được làm mất kết quả của user.

Nguồn: [Langfuse tracing](https://langfuse.com/docs/observability/overview),
[Langfuse và OTel](https://langfuse.com/integrations/native/opentelemetry),
[Signals được hỗ trợ](https://langfuse.com/faq/all/opentelemetry-logs-metrics-span-links),
[OTel components](https://opentelemetry.io/docs/concepts/components/),
[Prometheus overview](https://prometheus.io/docs/introduction/overview/).

## BYOK: người dùng cấu hình key LLM của họ

1. User chọn provider/model hỗ trợ trong Settings, nhập hoặc thay key và test
   connection. Membership quyết định key thuộc cá nhân hay workspace và ai được dùng.
2. Backend nhận key qua HTTPS, mã hóa bằng secret store/KMS; DB chỉ giữ ciphertext
   hoặc secret reference, version và metadata. UI chỉ nhận trạng thái và giá trị mask.
3. Job lưu `connection_id`, credential version và model config snapshot. Worker
   xác thực tenant/connection còn hiệu lực, resolve credential rồi dựng adapter cho
   invocation. Không thay key của một global workflow giữa hai request khách hàng.
4. Key chỉ đi đến endpoint provider đã được đăng ký. Không đưa key vào prompt,
   telemetry, localStorage, artifact, Git hoặc API trả lại cho client.
5. Có rotate/delete/revoke, audit sử dụng và giới hạn concurrency/token/time/cost.
   Job dùng connection đã bị thu hồi phải dừng hoặc yêu cầu chọn lại connection.
6. Không âm thầm dùng platform key khi BYOK lỗi. Nếu có chế độ platform credits,
   user phải chọn rõ; kiểm tra quota và ghi usage cho cả requests retry.

Model registry cần ghi capabilities như JSON/tool calling, model IDs, limits và
allowlist endpoint. API tương thích OpenAI với URL tùy ý cần policy egress/SSRF
riêng trước khi mở cho khách hàng. Key decryption phải được ràng buộc với tenant
và credential version; worker chỉ được quyền cần cho job đó.

Lát cắt BYOK đầu nên dùng DeepSeek và Gemini đã có adapter API key. Bedrock hiện
dùng AWS credential chain; không đưa nó vào một form API key chung rồi coi là đã
hỗ trợ. Cần connection/auth adapter phù hợp với AWS role hoặc cơ chế được chọn.

[AWS KMS](https://docs.aws.amazon.com/kms/latest/developerguide/concepts.html) là
một lựa chọn để quản lý khóa mã hóa. Chọn secret store và vòng đời mã hóa cụ thể
khi triển khai, không coi `.env` hoặc một trường plaintext trong DB là BYOK.
API key là secret cần giải mã để gọi provider, vì vậy chỉ hash như password là
không đủ cho use case này.

LLM connection tách khỏi AWS account connection. Có thể dùng platform pricing
role để trả giá công khai; AWS account access của khách hàng nếu bổ sung sau này
cần một cơ chế phân quyền riêng. Chi phí LLM và ước tính hóa đơn infrastructure
là hai số liệu khác nhau trong UI và database.

## Version control, restore và rollback

- Mỗi thay đổi sinh/sửa code tạo immutable project revision, gắn parent, source
  hash, run, user decisions, tool evidence và model/prompt/config version.
- Restore revision cũ tạo **revision mới** từ snapshot đó, giữ lịch sử và kiểm tra
  stale head. Có diff trước khi xác nhận; validation chạy trên candidate mới.
  Không tái sử dụng PASS khi source hoặc điều kiện kiểm tra không còn phù hợp.
- Git export/integration có thể bổ sung; app-native revision history không cần
  phụ thuộc Git. Snapshot/hash hiện có chỉ là nền tảng, chưa phải restore workflow.
- Rollback release của assistant dùng versioned build, feature flags và migration
  tương thích. Khôi phục code Terraform không đồng nghĩa khôi phục tài nguyên AWS.
- Khi có apply trong tương lai, cần plan, duyệt tác động, state locking, quyền
  riêng và phương án phục hồi dữ liệu. Không hứa Terraform undo được mọi thay đổi
  hoặc cho phép ghi đè state để giả lập rollback. Hiện apply vẫn ngoài phạm vi.

## Guardrails và rollout

Guardrails cần bao phủ input/secrets, tool permissions, filesystem/network scope,
budget và verifier gates. Tool writes gắn với project/revision và policy; nội dung
docs, repository và tool output là dữ liệu không đáng tin cậy. Backend quyết định
tool nào được chạy; lời nói của model không cấp quyền hay đổi FAIL thành PASS.

Gradual rollout áp dụng cho cả code, prompt/model, tool permissions và workflow
mới: internal users → pilot workspaces → cohort mở rộng. Pin version/flags theo run
để một task đang chạy không đổi hành vi giữa chừng. Có kill switch và release
rollback; xác định gate từ lỗi, latency, usage/cost và evaluation, không chỉ nhìn
HTTP uptime. Chọn chi tiết cohort sau khi có dữ liệu vận hành.

## Thứ tự triển khai đề xuất và bằng chứng cần có

| Lát cắt | Phạm vi | Bằng chứng trước khi mở rộng |
| --- | --- | --- |
| P0 — Identity/data foundation | User/workspace, auth, scoped repositories, PostgreSQL migrations, audit/correlation IDs | Không đọc/ghi chéo tenant; migrate và backup/restore được kiểm thử |
| P1 — Workspace continuity | Conversation độc lập, generation → project revisions, artifact store, restore UI/API | Tạo/sửa/restore qua UI; lịch sử và source hashes/evidence nhất quán |
| P2 — Jobs + telemetry | Durable jobs/checkpoint/budgets/cancel; Langfuse spans, OTel metrics/log correlation, guardrails | Restart/retry không nhân đôi side effects; nhìn thấy từng model/tool attempt và lỗi, có alert |
| P3 — BYOK + usage | Settings, encrypted connections, per-invocation adapters, rotate/revoke, usage ledger/quotas | Hai tenant dùng hai key không trộn lẫn; không lộ secret; revoke/quota hoạt động cả với jobs chờ |
| P4 — Commercial pilot | Entitlements/subscription integration, retention/delete, release flags và operational runbooks | Pilot có SLO, restore drill, usage reconciliation và regression/evaluation gates |

Instrumentation và redaction tối thiểu bắt đầu từ P0, không đợi đến P2 mới có
trace IDs hoặc audit. Các lát cắt phải đi cùng một use case thực từ chat đến
revision/artifact và cost. Workload expansion vẫn cần thực hiện song song theo
roadmap engine; chuẩn hóa vận hành không tự mở rộng catalog hiện tại.
