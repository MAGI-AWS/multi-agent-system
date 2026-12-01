# MAGI-AWS v2: kiến trúc và roadmap

Ngày khảo sát và phỏng vấn: 2026-11-30.
Trạng thái: yêu cầu sản phẩm đã được xác nhận qua phỏng vấn; kiến trúc và roadmap
đã cập nhật sau phỏng vấn. Triển khai đang thực hiện theo từng lát cắt.
Đã có nền tảng projects (import, symbolic topology, revisions/diff, draft export)
và smoke evaluator tự chứa. Generation mới, agent editing, MCP, verifier jobs và
production multi-user còn ở roadmap. Xem [development.md](development.md) để biết
phạm vi thực tế, cấu trúc module và cách chạy.

Đã bổ sung lát cắt web server public HTTP: hỏi nhu cầu, region, size và cách cài
ứng dụng, rồi xuất Terraform/diagram/cost/handoff guide. Đây vẫn là một profile
cụ thể; IR/planner tổng quát và các workload khác chưa được coi là đã triển khai.

Cập nhật định hướng sản phẩm: đích đến là **Infrastructure Assistant** có hội thoại,
quản lý project và các công cụ; multi-agent engine là một phân hệ. Người dùng xác
nhận hướng thương mại nhiều khách hàng và muốn thêm BYOK cho các LLM được hỗ trợ.
Trạng thái telemetry, DB/chat/artifacts, version/rollback và thiết kế production
được rà soát riêng trong [production-readiness.md](production-readiness.md).
Tài liệu đó phân biệt rõ phần đã có và đề xuất, không coi mục M5 bên dưới là đã làm.

## 0. Yêu cầu đã chốt qua phỏng vấn

| Chủ đề | Quyết định của người dùng |
| --- | --- |
| Đầu ra | Sinh dự án Terraform, kiểm tra và xuất file |
| Phạm vi thực thi | Terraform fmt/init/validate và security scanner; chưa yêu cầu AWS credentials, plan hay apply |
| Workload | Ưu tiên các nhóm AWS phổ biến; không khóa hệ thống vào vài template đơn giản |
| Thiếu thông tin | Hỏi lại người dùng; lưu câu trả lời để không hỏi lặp |
| Tạo mới và chỉnh sửa | Cả hai; ví dụ đổi EC2 sang ECS trong dự án hiện có |
| Nhập dự án | Dán code, upload file hoặc ZIP; Git integration chưa thuộc phiên bản đầu |
| Sửa dự án có sẵn | Thay đổi tối thiểu, giữ tên resource/module và phần không liên quan |
| Topology | Đọc và hiển thị từ Terraform nhập vào; cập nhật khi thay đổi |
| Người dùng | Cả developer ít kinh nghiệm AWS và kỹ sư hạ tầng |
| Triển khai sản phẩm | Trước mắt dùng cá nhân/local; sau đó đưa lên production phục vụ nhiều người |
| LLM của khách hàng | BYOK theo user/workspace cho provider được hỗ trợ; cần thiết kế secret storage và usage/quota trước triển khai |
| Chất lượng, độ rộng, tốc độ, chi phí | Đều quan trọng; khi có đánh đổi, đưa phương án so sánh để người dùng chọn |

Quyết định kiến trúc bên dưới là cách đề xuất đáp ứng các yêu cầu này, không phải
những lựa chọn kỹ thuật mà người dùng đã trực tiếp chỉ định. Các quy định cụ thể
về model, số lượt sửa và ngân sách sẽ cấu hình được và điều chỉnh sau baseline.

## 1. Kết luận từ code hiện tại

MAGI-AWS hiện là một bộ sinh Terraform theo catalog có giao diện chat. Hướng
orchestrator có trạng thái, đầu ra có kiểu, đọc lại artifact để kiểm tra và xuất
sơ đồ từ Terraform là những phần nên giữ. Nút thắt là khả năng biểu diễn yêu cầu
và kiến trúc bị giới hạn ngay từ đầu pipeline.

| Quan sát trong repo | Hệ quả |
| --- | --- |
| `terraform.py:TOPOLOGIES` có 5 topology; `validate_design` yêu cầu kết quả bằng thiết kế đã tính sẵn | Planner chưa được chọn hay ghép một kiến trúc mới |
| `workflow.py:WRITER_PROMPT` yêu cầu chỉ trả bindings; `terraform.py:render` quyết định resource | Writer đang điền template; đổi model không mở rộng phạm vi |
| `catalog.py:INTAKE_PROMPT` giới hạn EC2 cô lập và S3 độc lập | Các workload cần kết nối giữa dịch vụ bị loại ngay từ intake |
| `providers.py` chỉ cung cấp `generate(prompt, context)` | Model chưa có vòng gọi công cụ, tra cứu provider/module hoặc đọc schema |
| `terraform_cli.py` chỉ chạy init và validate; TFLint/Checkov luôn SKIPPED trong workflow | Chưa có bằng chứng từ plan, scanner hoặc policy engine độc lập |
| DoD được biên dịch từ facts đã trích xuất | Nếu intake bỏ một yêu cầu, Reviewer có thể PASS mà không phát hiện phần bị bỏ |
| `_compile_graph()` không gắn checkpointer; service lưu requirements và stage | Có thể chạy lại từ requirements khi restart, chưa resume đúng candidate/node/budget đang dở |
| `app/backend/iac_studio/chat.py` chỉ append lời giải thích sau generation | Người dùng chưa sửa kiến trúc và xem revision/diff ngay trong hội thoại |
| Trước M0, test seed tìm file ngoài repo và có thể skip | Đã thay bằng `eval/smoke.json` và evaluator tự chứa; bộ external baseline lớn hơn vẫn chưa chạy |

Reviewer bằng quy tắc không phải nhược điểm. Cần giữ kiểm tra quyết định được và
bổ sung kiểm chứng ý định, bằng chứng công cụ cùng vòng sửa có mục tiêu. Tương tự,
không cần mỗi vai dùng một model khác nhau để trở thành hệ nhiều agent có ích.

### Các ca tái hiện trong fixture

| Yêu cầu | Kết quả hiện tại | Đánh giá |
| --- | --- | --- |
| S3 private Singapore, khôi phục file bị ghi đè | SUCCEEDED, có versioning | Thuộc phạm vi hỗ trợ |
| Website dùng EC2, ALB và RDS | Profile website hỏi/lưu thêm phạm vi; ALB/RDS chưa có trong renderer web server | Không tự bỏ các thành phần đó; người dùng phải chọn rõ nếu làm server trước |
| EC2 cho phép SSH từ IP công ty | WAITING_FOR_INPUT với câu hỏi về isolation | Chưa cung cấp workload truy cập được |
| S3 private với lifecycle xóa file sau 30 ngày | Trước M0: SUCCEEDED nhưng không có lifecycle rule | Đã thêm refusal guard và ca regression trong smoke suite; lifecycle generation vẫn chưa được hỗ trợ |

Ca cuối không chứng minh model thật cũng mắc lỗi: live intake có prompt yêu cầu
đánh dấu lifecycle là unsupported. Cần đánh giá hai chế độ riêng. Chưa chạy
benchmark model trả phí, Terraform CLI hoặc deploy AWS trong đợt khảo sát này.

## 2. Đối chiếu nghiên cứu và nền tảng

| Nguồn | Cơ chế được mô tả công khai | Áp dụng cho MAGI-AWS |
| --- | --- | --- |
| [MACOG, 2025](https://arxiv.org/html/2510.03902v1) | Kiến trúc trung gian có kiểu, vai chuyên trách, state machine, phản hồi từ Terraform/policy và sửa theo lỗi | Tổng quát hóa graph/IR và diagnostic routing; không sao chép số lượng agent |
| [HashiCorp Terraform MCP](https://developer.hashicorp.com/terraform/mcp-server/reference) | Tra provider docs, resource capabilities, module inputs/outputs và policy; thao tác HCP là một toolset riêng | Bổ sung knowledge/tool adapter, có nguồn và version |
| [AWS Labs migration guide](https://github.com/awslabs/mcp/blob/main/docs/migration-terraform.md) | AWS Labs hướng người dùng sang Terraform MCP chính thức của HashiCorp; thực thi CLI local và scanner cần giải pháp riêng | Không chọn server Terraform AWS Labs cũ làm dependency mới |
| [Brainboard](https://docs.brainboard.co/) | Thiết kế, code Terraform/OpenTofu, reference architectures, review và CI/CD trong một quy trình | Graph phải là dữ liệu nghiệp vụ đồng bộ với code, không chỉ là ảnh kết quả |
| [Spacelift Intent](https://github.com/spacelift-io/spacelift-intent) | MCP chuyển yêu cầu thành provider calls, lưu state, dependencies và operation timeline | Học cách mô hình hóa tool/state; đây là hướng gọi provider trực tiếp, không phải mẫu sinh HCL để sao chép nguyên |
| [env zero](https://www.envzero.com/blog/expanding-ai-in-envzero-pr-and-error-summaries) | Tóm tắt plan/cost trong PR và phân tích lỗi run | Hiển thị tác động và nguyên nhân lỗi từ bằng chứng thực thi |
| [IaC-Eval](https://github.com/autoiac-project/iac-eval) | Benchmark sinh IaC với yêu cầu và kiểm chứng intent | Đo kết quả trên bộ yêu cầu độc lập với DoD do chính agent sinh |

Đây là đối chiếu paper, source và tài liệu chính thức, không phải kết quả tự vận
hành thử các nền tảng thương mại. Tài liệu sản phẩm không đủ để khẳng định kiến
trúc multi-agent nội bộ của họ. Kết quả benchmark trong paper cũng không phải cam
kết chất lượng cho MAGI-AWS.

## 3. Đích sản phẩm

Một workspace cho phép người dùng mô tả hoặc nhập Terraform, đọc topology, so
sánh phương án, tạo/chỉnh code, kiểm chứng và xuất một revision có bằng chứng.
Giao diện cơ bản và nâng cao dùng cùng workflow và cùng gate kiểm chứng.

Bản refactor này dùng fmt/init/validate, security scanner và intent checks làm
gate. Speculative plan, AWS deployment và GitOps là các khả năng mở rộng về sau,
không phải dependency hay điều kiện PASS trong phạm vi đã chốt.

Các nhóm workload mục tiêu:

1. Web/backend: VPC, subnets, security groups, EC2/ECS, ALB, scaling, logs và database.
2. Serverless API: API Gateway, Lambda, DynamoDB và IAM liên quan.
3. Storage/static delivery: S3, CloudFront, OAC và các policy cần thiết.

Đây là thứ tự triển khai đề xuất cho phạm vi người dùng gọi là phổ biến, không
phải bảng xếp hạng thống kê mức sử dụng AWS. Mỗi nhóm chỉ công bố được hỗ trợ sau
khi có scenario tests; không hứa hỗ trợ toàn bộ AWS ngay từ đầu.

**Lát cắt nghiệm thu đầu tiên đề xuất:** nhập dự án EC2 + ALB, đọc topology, yêu
cầu đổi compute sang ECS, hỏi các thông tin còn thiếu, sửa tối thiểu, chạy các
gate và xuất code/diff/topology mới. Nếu dự án có database hoặc tài nguyên khác
không liên quan thì giữ nguyên chúng. Đây là ca người dùng nêu trong phỏng vấn,
thay cho đề xuất ban đầu chỉ tập trung website tĩnh.

## 4. Kiến trúc được đề xuất

```mermaid
flowchart TD
    U[Chat và workspace] --> S{Tạo mới hay nhập dự án?}
    S -->|Code hoặc ZIP| I[Import, index và đọc topology]
    I --> R[Requirements agent]
    S -->|Tạo mới| R
    R --> Q{Còn thiếu hoặc mâu thuẫn?}
    Q -->|Có| U
    Q -->|Không| L[Requirement ledger]
    L --> A[Architect agent]
    K[Provider schemas, docs, approved modules] --> A
    A --> O{Có đánh đổi cần người dùng chọn?}
    O -->|Có| B[So sánh phương án và chọn]
    B --> G[Architecture IR có kiểu]
    O -->|Không| G
    G --> W[Terraform builder agent và compiler]
    K --> W
    W --> C[Candidate workspace theo revision]
    C --> V[Verifier tools]
    L --> J[Intent reviewer]
    G --> J
    V --> J
    J --> D{Bằng chứng đạt yêu cầu?}
    D -->|Lỗi design| A
    D -->|Lỗi code hoặc policy| W
    D -->|Đạt| P[Artifact bundle, diagram, report và diff]
    P --> U
```

### Vai trò và ranh giới

| Thành phần | Đầu ra | Điều kiện quan trọng |
| --- | --- | --- |
| Requirements agent | Requirement ledger, câu hỏi, decisions | Mỗi yêu cầu gắn với câu người dùng; thiếu thông tin ảnh hưởng cấu hình phải hỏi, không âm thầm mặc định |
| Architect agent | Phương án, graph có resource/module, references, network/data-flow và lý do chọn | Được ghép thành phần; đưa đánh đổi cho người dùng chọn khi cần, sau đó qua capability/schema validation |
| Knowledge adapter | Provider schema, docs, module metadata có source/version/hash | Dùng schema của version đã pin; không lấy latest rồi trộn với provider cũ |
| Terraform builder | Nhiều file HCL, variables, outputs, thay đổi theo diagnostics | Ưu tiên module đã duyệt và compiler có kiểu; hỗ trợ mở rộng resource |
| Verifier | Kết quả máy đọc được từ các công cụ | Quy tắc bắt buộc quyết định PASS/FAIL; tool không chạy phải là UNKNOWN/SKIPPED |
| Intent reviewer | Mapping requirement → resource/check/evidence; gaps và repair target | Model được phát hiện thiếu sót; không được biến tool FAIL thành PASS |
| Orchestrator | Routing, checkpoint, retry/token/time budgets | Điều khiển bằng code, tránh vòng agent tự trao đổi không giới hạn |

Tool dùng chung là thư viện có interface rõ ràng. MCP là adapter để truy cập tool
bên ngoài, không phải một agent, và không bắt buộc mọi tool local phải bọc MCP.

### Knowledge và lựa chọn của người dùng

- AWS documentation/knowledge adapter phục vụ reasoning về dịch vụ, kiến trúc,
  region và best practices. Bắt đầu bằng nguồn tài liệu read-only không đòi hỏi
  quyền vào tài khoản đích, chẳng hạn
  [AWS Documentation MCP](https://awslabs.github.io/mcp/servers/aws-documentation-mcp-server).
- HashiCorp Terraform MCP phục vụ tra resource/module và tài liệu tương ứng.
  Schema máy đọc được lấy từ provider version đã pin khi cần.
- Tool registry giới hạn vào các tool đọc cần cho generation; không mặc định mở
  tool thao tác tài nguyên AWS. Chỉ thêm cấu hình MCP vào IDE không đủ: core cần
  client/tool adapter và phải đưa kết quả tra cứu vào đúng node của workflow.

Khi có nhiều phương án hợp lệ, hệ thống trình bày khoảng 2–3 phương án có liên
quan: topology dự kiến, thành phần thay đổi, độ phức tạp vận hành, ưu/nhược điểm
và những thông tin còn thiếu. Tách lựa chọn kiến trúc khỏi lựa chọn ngân sách
thực thi AI. Nếu người dùng đã yêu cầu rõ EC2 → ECS thì giữ quyết định đó, chỉ hỏi
những lựa chọn còn thiếu; không bắt chọn lại ở mọi lượt chat.

Đối với đánh đổi thời gian/chi phí xử lý, đưa các mức nhanh, cân bằng hoặc phân
tích kỹ để người dùng chọn khi cần. Các mức có thể khác model, độ sâu tra cứu,
số vòng repair hay review bổ sung; **đều phải giữ các gate bắt buộc đã chốt**.
Hết ngân sách thì lưu draft và giải thích phần chưa đạt, cho người dùng chọn
tiếp tục với ngân sách mới. Bản nháp có thể hiển thị sớm và gắn nhãn rõ ràng.

Không tự đặt thời gian hoặc giá tiền tưởng như đã đo. Chỉ hiển thị ước lượng khi
có số liệu/căn cứ, kèm giả định và độ bất định. Chi phí gọi model và chi phí hạ
tầng AWS là hai đại lượng riêng; báo cáo runtime ghi lại usage thực nếu có.

### Import, topology và sửa tối thiểu

Input đầu tiên gồm dán code, `.tf`/`.tf.json`, nhiều file và ZIP dự án. Với ZIP,
kiểm tra đường dẫn và giới hạn dung lượng trước khi giải nén; loại `.terraform`,
state và secrets khỏi nội dung gửi model. Không thực thi code/provisioner do
người dùng tải lên. Dự án nhiều file phải được index thành một workspace.

Lưu nguyên bản file và chỉ mục địa chỉ resource, module, variable, output,
provider, locals, references và vị trí trong source. `count`, `for_each`, module
chưa resolve và biểu thức chưa biết phải hiển thị trạng thái symbolic/unknown;
không vẽ các instance hoặc connections mà hệ thống chưa chứng minh được.

Topology là cấu hình đọc từ code, không phải phát hiện hạ tầng đang chạy trên
AWS. Phân biệt dependency/reference với đường mạng hoặc data-flow suy ra. Người
dùng xem graph tổng quan, click node để xem source/configuration và xem thay đổi
giữa hai revision.

Hai đường tạo code dùng chung contracts và verifier:

- Tạo mới: Builder ghép resource/module qua IR và sinh dự án nhiều file.
- Chỉnh sửa: Builder đề xuất changeset có mục tiêu trên source gốc. Patching
  giữ file layout, comments, tên resource/module và block không liên quan; tránh
  render lại toàn bộ dự án từ graph vì dễ mất thông tin hoặc tạo diff lớn.

Đổi EC2 → ECS cần nhận diện dependencies và hỏi container image, ports, health
check, launch model cùng network/IAM còn thiếu. Không suy đoán rằng AMI/user-data
có thể đổi trực tiếp thành container. Reuse ALB, database và tài nguyên không
liên quan khi phù hợp; chỉ đổi các block/references thực sự cần đổi.

Đầu ra gồm revision mới, code diff và topology diff. Khi chưa chạy plan, mô tả
đây là thay đổi cấu hình phân tích tĩnh; không khẳng định chính xác tài nguyên
AWS nào chắc chắn bị destroy/replace hoặc migration sẽ không gián đoạn.

Nếu dự án nhập vào đã có lỗi kiểm tra ở phần ngoài yêu cầu sửa, báo cáo phải tách
baseline findings và lỗi mới phát sinh. Không âm thầm sửa tài nguyên không liên
quan hoặc bỏ qua gate: khi lỗi cũ vẫn blocking, hỏi người dùng có mở rộng phạm vi
sửa hay giữ bản nháp. Chỉ gọi bản xuất là đạt khi các gate bắt buộc thực sự đạt.

### Dữ liệu trung gian

- `Requirement`: id, source_text, constraint, scope, resolution, verifier_binding.
- `ArchitectureIR`: schema_version, nodes, references, access/data-flow edges,
  provider/module versions, assumptions và constraints.
- `Candidate`: revision, file manifest, content hashes và parent revision.
- `Diagnostic`: tool, code, severity, resource address, file/range,
  requirement_ids, repair_target, evidence reference.
- `RunCheckpoint`: node, input/output artifact refs, candidate revision,
  requirements revision, tool execution IDs và budgets còn lại.
- `Decision`: câu hỏi, phương án so sánh, lựa chọn của người dùng, requirement
  revision và execution profile đã chọn.
- `ChangeSet`: base revision/hash, source edits, impacted addresses, lý do và
  các constraint phải giữ nguyên; phát hiện conflict trước khi áp dụng vào revision.

Không dùng graph giao diện hiện tại làm IR trực tiếp: nó được tạo sau generation
và chủ yếu chứa nodes để vẽ. IR v2 phải biểu diễn dependencies và constraints trước
generation, rồi được đối chiếu với code/plan thực tế sau đó.

Ví dụ yêu cầu “bucket không public nhưng website truy cập được” cần tách thành
hai constraint: S3 không public; CloudFront là điểm truy cập. Graph phải biểu diễn
OAC và bucket policy kết nối hai dịch vụ. Một rule `s3.private = true` riêng lẻ
không đủ chứng minh yêu cầu website đã được đáp ứng.

### Kiểm chứng và sửa

1. Parse HCL và kiểm tra cấu trúc/capability của candidate workspace.
2. Chạy `terraform fmt`, `init -backend=false` và `validate -json`.
3. Chạy TFLint và Checkov theo policy pack có version; phân biệt blocking và advisory.
4. Kiểm tra policy/intent trên HCL, IR đã parse lại và bằng chứng scanner;
   kiểm tra cả constraints bảo toàn khi sửa dự án.
5. Ghi rõ phần đã kiểm tra, phần chưa biết và mức bằng chứng đạt được.
6. Đưa diagnostics về đúng vai, sửa candidate mới và kiểm tra lại.

Plan JSON chỉ thuộc tầng mở rộng sau này, không chạy ngầm trong các bước trên.

[Terraform validate](https://developer.hashicorp.com/terraform/cli/commands/validate)
kiểm tra cú pháp và nhất quán nội bộ, không xác nhận remote services.
[Terraform plan](https://developer.hashicorp.com/terraform/cli/commands/plan) cho
phép xem thay đổi dự kiến nhưng không thay thế kiểm tra sau deploy.
[OPA](https://www.openpolicyagent.org/docs/terraform) và
[Checkov plan scanning](https://www.checkov.io/7.Scan%20Examples/Terraform%20Plan%20Scanning.html)
có thể dùng plan JSON; unknown/computed values phải được xử lý, không tự coi là đạt.

Mỗi lỗi cần có code, vị trí và repair target. Hết budget, lặp lại cùng candidate
hash hoặc tool không dùng được phải dừng với lý do rõ ràng. Không sửa requirements
để làm kết quả kiểm tra trông đạt. Test expectation độc lập với ledger do agent tạo.

### Phân loại lỗi và đường phục hồi

Các nhánh hiện tại đã được kiểm tra bằng model/validator giả lập:

| Tình huống | Code hiện tại | Quyết định cho v2 |
| --- | --- | --- |
| Model trả JSON/schema sai | Gọi lại một lần, chỉ nhắc schema chung; sau đó lỗi MODEL_OUTPUT_INVALID | Gửi field-level diagnostics cùng đầu ra trước đó; có budget riêng cho format repair |
| Reviewer không đạt DoD | Quay về Planner/Writer; tối đa 3 candidate, rồi REPAIR_LIMIT | Giữ routing theo lỗi, thêm phát hiện không tiến triển và lịch sử candidate |
| Terraform validate FAIL | Sinh lại tối đa 2 lần; sau đó TERRAFORM_CHECK_FAILED | Sửa theo file/range/address, rồi chạy lại các kiểm tra bị ảnh hưởng |
| Terraform init FAIL | Dừng sau candidate đầu | Phân biệt lỗi cấu hình/provider/module và lỗi môi trường; chỉ tái sinh code khi lỗi thuộc code |
| Validator timeout/UNKNOWN | Dừng sau candidate đầu | Tool retry có giới hạn hoặc chờ khắc phục môi trường; tuyệt đối không đổi UNKNOWN thành PASS |
| HCL không parse hoặc không qua preflight | RENDERER_ERROR, không sửa lại | Nếu HCL do model sinh thì gửi diagnostics về Builder; nếu compiler lỗi thì báo lỗi hệ thống |
| Xuất diagram/manifest gặp exception | Service trả PIPELINE_ERROR | Lưu candidate đã kiểm tra, retry export riêng; không gọi lại toàn bộ model pipeline |
| Lỗi khi plan/apply hoặc workload chạy trên AWS | Chưa có runner cho các bước này | Plan là tầng kiểm chứng riêng; khi bổ sung deployment thì cần workflow vận hành và kiểm tra sau deploy riêng |

Trong v2, Intake là một stage gồm trích xuất bằng model và gate bằng code. Model
đề xuất yêu cầu/câu hỏi; gate kiểm tra capability, dữ liệu bắt buộc và tính đầy đủ
của ledger trước khi đóng băng requirements. Không để một lời khẳng định của model
thay cho kiểm tra schema hay khả năng hỗ trợ của hệ thống.

Kết quả cần ghi rõ mức bằng chứng: mới sinh code, đã validate, đã kiểm chứng plan,
hay đã kiểm tra sau deploy. Đây là phân loại dự kiến trong report/UI, chưa phải
thay đổi các status API hiện tại. Không dùng SUCCEEDED để ngầm khẳng định ứng dụng
đã chạy được khi hệ thống mới hoàn thành generation.

Candidate thất bại cần được giữ làm bản nháp phục vụ sửa/debug, có nhãn kiểm chứng
rõ ràng. Chỉ artifact đã qua gate bắt buộc mới được xuất dưới dạng bản đã kiểm chứng.
Diagram và manifest được sinh từ đúng revision đó, không sửa nội dung để che lỗi.

### Persistence, tool runner và quan sát

- Giữ FastAPI và SQLite cho triển khai local; chưa cần tách microservice.
- Dùng một runner production thống nhất. LangGraph phù hợp khi gắn checkpointer
  thật; chạy chung node bằng Python vẫn hữu ích cho unit test. Chỉ đổi tên engine
  không tạo thêm khả năng. [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence)
  mô tả checkpoint theo thread và store cho dữ liệu dùng qua nhiều lần chạy.
- Lưu toàn bộ trạng thái cần resume và execution ID, không chỉ stage label.
  Resume phải giữ được retry budget và không chạy lại bước đã thành công tùy tiện.
- Chạy tool trong workspace/container có giới hạn, lệnh có kiểu và timeout;
  không nhận shell command tùy ý từ model. Credential không đưa vào model context.
- Tool retrieval read-only tách khỏi tool thực thi Terraform; endpoint MCP remote
  phải được cấu hình/duyệt bởi người vận hành.
- Event gửi lên UI gồm stage, tool, artifact revision, diagnostics và kết quả;
  không cần xuất chuỗi suy nghĩ nội bộ. Theo dõi model calls, tokens, latency và
  repair outcomes, với cơ chế loại secret khỏi log.

### Ranh giới hai repo

`multi-agent-system` sở hữu schemas, agents, tool adapters, workflow, verifier,
persistence, API và evaluation. `app` sở hữu web composition, chat UX, editor,
diagram, diff và các màn hình tương tác. Không viết một workflow thứ hai ở web.

Khi develop hai repo cạnh nhau, app cần dùng core editable từ checkout local.
Khi release, pin core vào version hoặc commit. Requirement trỏ Git không pin hiện
tại khiến máy clone mới có thể nhận core khác với bản đã test; cần xử lý ở mốc nền tảng.

### Local trước, production sau

Phiên bản đầu dùng một người/local, FastAPI, SQLite và worker có giới hạn. Từ
đầu, contracts cần có workspace/project/revision IDs, storage interface và job
interface để có thể thay persistence/runner khi triển khai nhiều người dùng.
Không cần tách microservice hay triển khai cluster trong giai đoạn local.

Trước khi phục vụ người dùng khác: thêm authentication, ownership cho project,
run/artifact; kiểm tra quyền truy cập server-side; job và filesystem isolation;
quota/cancellation và cấu hình secrets. Tách backend phục vụ web khỏi job runner
khi cần scale. Chuyển SQLite sang database và queue phù hợp sau khi có yêu cầu
concurrency đo được; không chia sẻ một SQLite worker như kiến trúc multi-tenant mặc định.

Trải nghiệm cơ bản giải thích lựa chọn, hỏi rõ và tóm tắt ảnh hưởng. Trải nghiệm
nâng cao hiển thị source, modules, diagnostics, diff và tool evidence. Hai trải
nghiệm dùng chung model dữ liệu và tiêu chuẩn kiểm chứng, không tạo hai core khác nhau.

## 5. Roadmap có điều kiện nghiệm thu

| Mốc | Việc triển khai | Điều kiện hoàn thành |
| --- | --- | --- |
| M0 — Baseline | Bộ scenario tự chứa; tách fixture/live; sửa ca bỏ sót yêu cầu; chuẩn hóa dev dependency và contracts import/edit/export | Clone riêng chạy được regression; có ca tạo mới, import topology và EC2 → ECS; báo cáo coverage/correctness tách biệt |
| M1 — Import và workspace | Index nhiều file/ZIP, source locations, IR, ownership-ready IDs, revisions, topology reader | Đọc và vẽ dự án có resource/module/reference; unknown được đánh dấu; source gốc được giữ nguyên |
| M2 — Verifier nền tảng | Runner fmt/init/validate, security scanner, diagnostics schema, policy pack, failure routing, checkpoint | Công cụ thật chạy trong kiểm thử; lỗi và UNKNOWN chặn bản đạt; lưu và resume được candidate cùng budget; so sánh constraints trước/sau |
| M3 — Chỉnh sửa bằng agent | Requirements/Architect/Builder, AWS/Terraform knowledge adapters, hỏi lại, so sánh phương án, changeset tối thiểu | EC2 → ECS đi xuyên suốt UI → hỏi → sửa → kiểm tra → diff/topology/export; tài nguyên không liên quan giữ nguyên; không cần AWS credentials |
| M4 — Tạo mới và mở rộng workload | Sinh nhiều file ngoài 5 topology cũ; web/backend trước, rồi serverless và storage/CDN; basic/advanced views | Mỗi workload có scenario tests; source và graph đồng bộ; execution profile không hạ gate bắt buộc; xuất project có bằng chứng kiểm chứng |
| M5 — Production cho nhiều người | Authentication/ownership, isolated jobs/files, quotas, cancellation, persistence/queue và vận hành | Một người không truy cập workspace của người khác; kiểm thử concurrent jobs; phục hồi và usage tracking có bằng chứng |

M1–M4 nên phát triển theo một lát cắt end-to-end của workload đầu tiên để phát
hiện sớm vấn đề hợp đồng giữa agent, tool và UI. Không xây xong mọi framework rồi
mới thử một yêu cầu thực. Mỗi mốc là một nhóm PR nhỏ có evidence, chưa gắn deadline
khi chưa chốt nguồn lực và môi trường kiểm thử.

## 6. Đo chất lượng

Nguồn dataset đã kiểm tra, revision/license, giới hạn static evaluation và thiết
kế bộ baseline nằm tại [evaluation-baseline.md](evaluation-baseline.md).

Tách hai bộ: regression của phạm vi đã hỗ trợ và bộ target cho workload v2. Đúng
khi từ chối một yêu cầu ngoài scope không được tính là đã hỗ trợ workload đó.

Theo dõi tối thiểu:

- Coverage theo workload và độ phức tạp graph.
- Tỷ lệ đạt ngay candidate đầu và sau budget sửa cố định.
- Parse, validate, scanner, policy và intent pass rates theo từng tầng.
- False success: báo hoàn thành nhưng thiếu constraint người dùng.
- Clarification correctness: hỏi đúng thông tin còn thiếu, không lặp câu đã trả lời.
- Repair success, số lần gọi model, tokens, latency và chi phí model ghi nhận.
- Resume correctness và độ đồng nhất giữa IR, HCL, diagram.
- Edit preservation: file/block/address không liên quan có được giữ nguyên;
  diff có giới hạn đúng phạm vi người dùng yêu cầu hay không.
- Đánh giá theo execution profile, không gộp mọi ngân sách vào một tỷ lệ chung.

Khởi đầu bằng smoke suite khoảng 10 ca để kiểm tra harness, sau đó bộ baseline
đề xuất 100 ca gồm generation, clarification, edit, topology/preservation và
failure/recovery. Dùng subset IaC-Eval và Ambig-IaC có revision; edit fixture nội
bộ và Multi-IaC-Eval cần kiểm tra quyền sử dụng. Tách holdout theo nguồn/family,
đặc biệt Ambig-IaC dẫn xuất từ IaC-Eval. Kiểm tra provider/toolchain trước khi
dùng, và không đưa reference answers vào prompt/RAG của agent đang được đánh giá.

Điều kiện release: các acceptance case đã duyệt phải có kết quả và evidence đầy
đủ; lỗi critical không được biến thành PASS. Tỷ lệ benchmark và mức coverage phải
báo cáo riêng. Chưa đặt tỷ lệ thành công model tùy ý khi chưa có baseline đo thật.

## 7. Các quyết định để review

1. Workspace sinh, đọc topology, chỉnh sửa và xuất Terraform; fmt/init/validate
   cùng security scanner là gate. Plan/apply/GitOps ở ngoài bản refactor này.
2. Import qua dán code/file/ZIP; sửa tối thiểu, giữ tên và phần không liên quan;
   mọi thay đổi thành revision có diff.
3. Hỏi người dùng khi thiếu thông tin; đưa phương án so sánh khi có đánh đổi,
   lưu decisions và không tự giảm chất lượng kiểm tra để đạt ngân sách.
4. Typed IR cho reasoning/topology; compiler cho tạo mới, source-aware patching
   cho code có sẵn; cùng dùng verifier độc lập và checkpoint.
5. AWS documentation/knowledge và Terraform MCP cho tra cứu; runner local/container
   cho kiểm chứng. Chọn tools read-only phù hợp phạm vi chưa cần AWS credentials.
6. Lát cắt đầu tiên là import/đọc topology và chuyển EC2 → ECS; sau đó mở rộng các
   workload phổ biến theo scenario tests.
7. Local một người trước; chuẩn bị ranh giới dữ liệu/job để lên production nhiều
   người dùng, và có mốc production riêng trước khi public.
8. Triển khai tăng dần từ M0/M1; giữ API generation cũ trong khi thêm workspace
   contracts. Không đánh dấu hoàn tất verifier/agent editing chỉ vì đã có parser
   và revisions. Xem development guide để đối chiếu tiến độ thực tế.

## 8. Đối chiếu engine cũ của người dùng

Đã đọc source, prompts, graph, tests và đếm lại các trường kết quả đã lưu từ
[repo tham khảo](https://github.com/PhanManhTan/multi-agent-secure-deployable-aws-terraform-generation/tree/7956123afd871dc4cda6d8dbedcea65e0ddb229b),
commit `7956123afd871dc4cda6d8dbedcea65e0ddb229b` (2026-05-30). Không chạy graph,
benchmark hay apply/destroy của repo đó. Các số bên dưới là kết quả lịch sử được
commit trong repo, không phải một lần đánh giá/deploy mới.

### Những phần đáng kế thừa

| Phần của engine cũ | Giá trị và cách đưa vào assistant |
| --- | --- |
| Architect trả `resources` / `data_sources`, attributes / nested blocks / references | Phạm vi rộng hơn bindings của vài topology. Chuyển thành IR có kiểu, gắn provider schema/version, requirement IDs và provenance; conversation thu thập nhu cầu trước bước này |
| Engineering kiểm tra resource/data-source declarations còn thiếu so với plan | Tạo một verifier độc lập cho coverage và connections, mở rộng đến module/outputs; kiểm tra cả ý định gốc để lỗi bỏ sót ở Planner không đi xuyên pipeline |
| Diagnostic gồm error type, root cause, fix instruction và history | Giữ làm hợp đồng giữa verifier và repair router; lỗi schema → builder, thiếu resource → architect, lỗi môi trường → chờ người vận hành; policy mandatory do code quyết định |
| Retry counters riêng từng agent, signature phát hiện lặp/oscillation | Lưu theo run/checkpoint, thêm token/time budgets và cancellation; checkpoint thật thay vì chỉ giữ trong state của graph |
| Tool wrappers và per-run working directories | Chuyển thành adapters có JSON results, version/timeout, sandbox và credential scope; giữ lỗi tool riêng với lỗi source |
| Evaluation tách resource coverage, literal intent, validate/plan, Rego và deploy | Dùng các metrics tách biệt; gắn rõ pass/fail/not-run/unknown và version của dataset/tools. Lấy các failure patterns làm regression cases, thêm tập held-out |

Nguồn: [Architect](https://github.com/PhanManhTan/multi-agent-secure-deployable-aws-terraform-generation/blob/7956123afd871dc4cda6d8dbedcea65e0ddb229b/agents/architecture.py),
[Engineering](https://github.com/PhanManhTan/multi-agent-secure-deployable-aws-terraform-generation/blob/7956123afd871dc4cda6d8dbedcea65e0ddb229b/agents/engineering.py),
[State](https://github.com/PhanManhTan/multi-agent-secure-deployable-aws-terraform-generation/blob/7956123afd871dc4cda6d8dbedcea65e0ddb229b/core/state.py),
[repair routing](https://github.com/PhanManhTan/multi-agent-secure-deployable-aws-terraform-generation/blob/7956123afd871dc4cda6d8dbedcea65e0ddb229b/agents/validation.py#L469-L501),
[tool wrappers](https://github.com/PhanManhTan/multi-agent-secure-deployable-aws-terraform-generation/blob/7956123afd871dc4cda6d8dbedcea65e0ddb229b/core/terraform.py).

### Các hành vi cần sửa trước khi đưa sang sản phẩm

1. `agents/security.py` trả CKV map rỗng khi model/parse lỗi. Trong
   `agents/validation.py:421–446`, Checkov fail hoặc không chạy được chỉ được log;
   plan pass vẫn cho overall pass. Vì vậy không gọi kết quả đó là đã qua security
   gate. Mandatory checks phải được cấu hình độc lập với model, thiếu tool là
   UNKNOWN/SKIPPED và không thỏa gate bắt buộc.
2. `core/terraform.py:138–200` tự tạo stub cho file/code/package thiếu. Điều này
   hữu ích trong benchmark nhưng có thể triển khai placeholder thay cho ứng dụng
   thật. Product cần missing-input diagnostics và artifact provenance. Cũng phải
   kiểm tra path nằm trong workspace trước khi đọc/ghi/copy file từ source.
3. `agents/engineering.py` có hơn 1.200 dòng, nhiều postprocess bằng regex và
   heuristics theo case. Học failure patterns để viết AST/schema-aware repairs,
   có diff và regression tests. Các template như autograder/cat-upload là pattern
   cụ thể; không dùng chúng làm bằng chứng planner tổng quát hoặc khả năng xử lý
   người dùng không biết infra.
4. Graph gọi deployment sau validation và dùng auto-approve. Auto-destroy phục vụ
   cleanup benchmark, không phải rollback. Helper `destroy_resources(code)` tạo
   workdir mới nên không có local state của lần apply trước; với local backend,
   destroy thành công ở đó không chứng minh tài nguyên trước đã được xóa. Giữ
   apply/destroy ngoài flow mặc định của assistant hiện tại.
5. `graph.py` compile không có persistent checkpointer; `core/llm.py` có global
   model/key và timeout bằng `future.result`. Hết thời gian chờ không dừng được lời
   gọi nền. Cần transport timeout/cancellation, per-invocation BYOK, durable jobs
   và trace/usage ledger ở tầng sản phẩm.
6. Trong `benchmark_pipeline.py:250`, `deployable_code_ok` có thể nhận true khi
   `deploy.ok is None`. Chế độ không deploy phải được báo NOT_RUN, không coi là
   đã chứng minh deployable. Rego benchmark trong runner cũng là metric riêng,
   không chặn việc deploy tiếp. Quyền gọi security/deploy phải tách khỏi score.

Nguồn:
[security selection](https://github.com/PhanManhTan/multi-agent-secure-deployable-aws-terraform-generation/blob/7956123afd871dc4cda6d8dbedcea65e0ddb229b/agents/security.py#L22-L40),
[Checkov gate](https://github.com/PhanManhTan/multi-agent-secure-deployable-aws-terraform-generation/blob/7956123afd871dc4cda6d8dbedcea65e0ddb229b/agents/validation.py#L421-L446),
[deployment/cleanup](https://github.com/PhanManhTan/multi-agent-secure-deployable-aws-terraform-generation/blob/7956123afd871dc4cda6d8dbedcea65e0ddb229b/agents/deployment.py#L492-L614),
[metrics](https://github.com/PhanManhTan/multi-agent-secure-deployable-aws-terraform-generation/blob/7956123afd871dc4cda6d8dbedcea65e0ddb229b/benchmark_pipeline.py#L238-L258).

### Đếm lại kết quả lịch sử

`result_full_174.json` có đúng 174 records: 171 architecture OK, 171 engineering OK,
151 validation OK, 99 Rego OK; deploy có 131 true, 28 false và 15 chưa có kết quả.
Các flags lưu trong file có 91 predeploy-strict, 81 end-to-end-strict, 141
code-predeploy, 122 deployable-code và 129 adjusted-code-success. Ví dụ 131/174
(75,3%) là trường deploy OK, còn 81/174 (46,6%) là tổ hợp strict; chúng đo những
điều khác nhau và không chứng minh website/app thực sự đáp ứng ý định người dùng.

File 34 cases là một kết quả riêng, không cộng với 174 cases như hai tập độc lập.
Dataset có dev/test/filter CSV và tests static, nhưng chưa chạy lại benchmark
trong lần review này. Cần kiểm tra provenance/license và giữ held-out trước khi
đưa corpus vào quy trình đánh giá thương mại.

Nguồn: [raw results](https://github.com/PhanManhTan/multi-agent-secure-deployable-aws-terraform-generation/blob/7956123afd871dc4cda6d8dbedcea65e0ddb229b/result_full_174.json),
[report](https://github.com/PhanManhTan/multi-agent-secure-deployable-aws-terraform-generation/blob/7956123afd871dc4cda6d8dbedcea65e0ddb229b/system_evaluation_report.md).

Hướng phát triển engine tiếp theo là Conversation/Decisions → provider-schema-backed
IR → compiler/source-aware patcher → independent verifier → diagnostic repair
router. Profile web server vừa thêm là một vertical slice để phục vụ case thật;
mở rộng lâu dài không nên phụ thuộc vào việc viết thêm một whitelist/topology cho
mỗi yêu cầu của người dùng. Product state, versioning/BYOK/observability vẫn tuân
theo [production-readiness.md](production-readiness.md).
