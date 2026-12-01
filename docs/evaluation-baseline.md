# Baseline đánh giá MAGI-AWS

Ngày kiểm tra nguồn: 2026-11-30. Đây là kế hoạch và khảo sát dữ liệu công khai;
chưa có kết quả chạy public dataset với model thật hoặc Terraform CLI/scanner.
Đã có evaluator nội bộ và `eval/smoke.json` (12 ca). Chạy bằng
`python -m iac_agent.evaluation --cases eval/smoke.json`; đây là smoke regression,
không phải điểm IaC-Eval hay baseline đầy đủ 100 ca đề xuất bên dưới.

## 1. Nguồn dữ liệu đã kiểm tra

| Dataset | Dữ liệu và quy mô | Dùng cho | License trong metadata |
| --- | --- | --- | --- |
| [IaC-Eval](https://huggingface.co/datasets/autoiac-project/iac-eval) | `data.csv`: 458 hàng; Prompt, Intent, Rego intent, Reference output, Resource, Difficulty | Tạo Terraform AWS từ yêu cầu; độ khó 1–6 | CC-BY-4.0 |
| [Multi-IaC-Eval](https://huggingface.co/datasets/AmazonScience/Multi-IaC-Eval) | `test.csv`: 709 hàng, trong đó 446 Terraform và 263 CloudFormation; initial, utterance, expected, source, source_repo, type | Sửa Terraform có sẵn theo yêu cầu | CC-BY-NC-4.0 |
| [Ambig-IaC](https://huggingface.co/datasets/znyang/ambig-iac) | Dataset card công bố 300 ca; đã đọc preview 10 ca với prompt, prompt_original, intent, main_tf, checks_rego, plan_json | Hỏi lại khi yêu cầu thiếu/mơ hồ; so sánh cấu trúc/thuộc tính | MIT |

Đã tải và đọc hai CSV cùng metadata tại revision bên dưới; Ambig-IaC mới kiểm
tra metadata và preview, chưa tải toàn bộ Parquet. Số hàng của Multi-IaC-Eval là
số đếm trên CSV công khai ở snapshot này; không suy từ số case trong paper.
CDK là dữ liệu riêng và không thuộc CSV Terraform/CloudFormation đã kiểm tra.

| Dataset | Revision được kiểm tra | File / SHA-256 |
| --- | --- | --- |
| IaC-Eval | `4a4e68a48d1d2bf3cb553a0afbcd173e1b519ff8` | `data.csv`: `f9be349e27595efa2bc362fb46917c4fcdd939dc5173a593c1efef2c3e59335f` |
| Multi-IaC-Eval | `e3dd91b42c13f20a86fb23a2cf8a5d84126f6fc3` | `test.csv`: `2d6cdfbae9b7c5a93f2aa36e20fb359ee43c042f6bd7b549697b01425d50c36a` |
| Ambig-IaC | `96429693e7164b024333e6d02f8c6b2d017e4ecb` | Chưa có checksum Parquet; không coi preview là toàn bộ dataset |

Multi-IaC-Eval phù hợp về mặt kỹ thuật cho edit, nhưng có nhãn NonCommercial.
Chưa đưa dữ liệu này vào bundle sản phẩm hoặc baseline thương mại mặc định;
cần làm rõ quyền sử dụng phù hợp trước khi dùng trong bối cảnh thương mại.
Có thể chuẩn bị edit suite tự xây từ dự án do mình sở hữu hoặc nguồn có quyền
sử dụng phù hợp để không làm tiến độ refactor phụ thuộc vào dataset này.

Nguồn gốc và mô tả:
[IaC-Eval repository](https://github.com/autoiac-project/iac-eval),
[Multi-IaC-Eval dataset card](https://huggingface.co/datasets/AmazonScience/Multi-IaC-Eval/blob/main/README.md),
[Multi-IaC-Eval paper](https://arxiv.org/abs/2509.05303),
[Ambig-IaC dataset card](https://huggingface.co/datasets/znyang/ambig-iac/blob/main/README.md),
[Ambig-IaC paper](https://arxiv.org/abs/2604.02382).

## 2. Vì sao cần nhiều bộ

Yêu cầu đã chốt gồm tạo mới, sửa tối thiểu, hỏi lại và đọc topology. IaC-Eval chủ
yếu chấm tạo mới, nên một tỷ lệ trên bộ này không đủ đại diện cho sản phẩm.
Multi-IaC-Eval cung cấp code trước/sau nhưng không tự chứng minh mọi chỉnh sửa
đều tối thiểu. Ambig-IaC phù hợp cho clarification, nhưng reference intent và
answers phải được giữ ở evaluator, không đưa sẵn cho agent được đánh giá.

Chưa tìm được trong các nguồn đã kiểm tra một bộ gold graph đầy đủ cho mọi yêu
cầu đọc topology, bảo toàn file/module và chuyển EC2 → ECS của sản phẩm. Cần bổ
sung case nội bộ cho các chức năng đó. Không coi dataset công khai là đáp án cho
mọi ranh giới sản phẩm.

## 3. Preflight dữ liệu trước khi chấm

1. Pin revision và checksum, giữ attribution/license cùng bản raw độc lập.
2. Lọc đúng Terraform và phân nhóm provider, version, modules và inputs cần thiết.
3. Kiểm tra reference với toolchain đã pin. Reference không chạy được phải có
   lý do và được tách thành `REFERENCE_INVALID` hoặc `UNSUPPORTED_TOOLCHAIN`;
   không tính là lỗi model.
4. Đối chiếu policy với requirements, phân biệt kiểm tra HCL/static và kiểm tra
   cần plan/runtime. Ghi mọi adaptation so với benchmark gốc.
5. Chọn subset theo độ khó, workload và provider; công bố cả excluded cases.

Khảo sát regex trên phần code ban đầu của 446 edit case tìm thấy 332 ca có resource
`awscc_*`, 162 ca có `aws_*` (có overlap), và 104 ca chỉ phát hiện resource `aws_*`.
Đây là thống kê sơ bộ, không thay cho parse và provider preflight. Snapshot này
có khoảng 223 nhóm source template sau khi bỏ chỉ số mutation cuối tên file.
Hệ thống hiện chỉ kiểm tra qua mirror provider `hashicorp/aws`, nên không thể
trộn toàn bộ 446 ca vào một điểm mà bỏ qua khác biệt provider.

IaC-Eval có phân bố difficulty trong CSV: 1: 45; 2: 95; 3: 113; 4: 58; 5: 72;
6: 75. Bắt đầu bằng subset phân tầng rồi tăng lên toàn bộ khi adapter đã ổn định.

## 4. Tương thích với phạm vi không chạy AWS plan

Phạm vi người dùng chọn là fmt/init/validate và security scanner, chưa cần AWS
credentials. Vì vậy baseline phải có hai tầng riêng:

- **Tầng chấm hiện tại:** parse/schema, Terraform validate, scanner và các intent
  assertions kiểm chứng được từ cấu hình. Edit thêm checks bảo toàn phần không
  liên quan. Topology chấm node/edge và loại quan hệ, không chấm vị trí pixel.
- **Tầng benchmark đầy đủ trong tương lai:** chạy plan và các policy cần plan,
  hoặc kiểm tra sau deploy trong môi trường riêng nếu phạm vi sản phẩm thay đổi.

Không dùng `plan_json` của reference để chấm như thể đó là plan của code model
vừa sinh. Không đưa HCL JSON tự chuyển đổi vào policy vốn viết cho plan JSON rồi
coi kết quả là tương đương. Policy không đủ bằng chứng phải là NOT_EVALUATED hoặc
UNKNOWN. Điểm static adaptation không so ngang trực tiếp với điểm benchmark gốc.

Tham khảo bộ kiểm chứng của
[IaC-Eval](https://github.com/autoiac-project/iac-eval) và giới hạn
[Terraform validate](https://developer.hashicorp.com/terraform/cli/commands/validate).

## 5. Bộ khởi đầu được đề xuất

| Suite | Quy mô đề xuất | Nguồn và nội dung |
| --- | --- | --- |
| Generation | 30 ca | IaC-Eval, phân tầng độ khó và nhóm web/backend, networking, storage, serverless |
| Clarification | 20 ca | Ambig-IaC, có evaluator/simulated user dựa trên hidden intent |
| Editing | 20 ca | Fixture nội bộ có quyền sử dụng phù hợp; edit ngoài dataset chỉ bổ sung khi quyền sử dụng đã rõ |
| Topology và preservation | 15 ca | Dự án nhiều file, module, count/for_each symbolic, gold node/edge đã review |
| Failure/recovery | 15 ca | Missing tool, timeout, invalid HCL, policy violation, retry exhaustion, export failure và resume |

Tổng 100 ca là mục tiêu bộ khởi đầu, chưa phải tập đã tải/chọn/chạy xong. Tạo
smoke suite khoảng 10 ca để kiểm tra harness trước khi dùng ngân sách model thật.
Các suite có thể tham chiếu cùng family, nhưng phải ghi rõ để không báo số task
độc lập sai. Fixture offline và live-model evaluation phải được báo cáo riêng.

Các ca riêng của MAGI-AWS cần có: EC2 → ECS có giữ ALB/database; container image
còn thiếu thì hỏi; giữ địa chỉ resource/module ngoài scope; import ZIP nhiều file;
unknown module không tự vẽ thành dependency chắc chắn; yêu cầu lifecycle không
được báo thành công nếu chưa đáp ứng; scanner blocking thất bại không xuất bản đạt.

## 6. Chấm kết quả và chống rò rỉ đáp án

- Không so nguyên chuỗi Terraform với reference vì nhiều cấu hình khác nhau vẫn
  có thể đúng. Dùng assertions độc lập về intent, resource/reference và constraints.
- Edit phải chấm phần được yêu cầu thay đổi và phần cần bảo toàn. Edit distance
  chỉ là một tín hiệu, không phải bằng chứng về tính đúng đắn.
- Clarification chấm câu hỏi cần thiết, câu hỏi thừa/lặp và kết quả sau câu trả lời.
  Simulated user chỉ tiết lộ thông tin được hỏi từ hidden intent.
- Ambig-IaC được dẫn xuất từ IaC-Eval. Group/deduplicate theo case nguồn hoặc
  reference family trước khi chia dev/holdout, không coi hai bộ là độc lập hoàn toàn.
- Multi-IaC-Eval có nhiều mutation từ một template. Chia theo template/source
  family, tránh code ban đầu xuất hiện ở cả dev và holdout.
- Không đưa reference code, expected code, policy hay holdout answers vào context,
  examples, memory hoặc RAG của agent đang được chấm.
- Chấm capability coverage và correctness riêng: từ chối đúng ngoài scope không
  đồng nghĩa với đã làm được workload. Không bỏ các ca ngoài catalog khỏi báo cáo
  mà không công bố.

## 7. Báo cáo baseline

Mỗi run ghi model/provider, prompt/workflow version, toolchain/policy pack,
dataset revision, source case ID, execution profile, budgets, status, diagnostics,
artifact hashes, model calls, tokens/usage nếu có và thời gian từng bước.

Báo cáo tổng hợp cần có coverage, pass ở candidate đầu, pass sau repair budget,
false-success rate, parse/validate/scanner/static-intent rates, edit preservation,
clarification quality và topology node/edge accuracy. Ghi rõ mẫu số của từng metric;
chỉ báo pass@1 chuẩn khi đúng protocol một attempt và oracle tương ứng.

So trước/sau refactor trên cùng holdout, model, toolchain và budget. So MCP bật/tắt
riêng để đo giá trị retrieval. Những kiểm tra mới không có ở baseline cũ cần báo
thành metric mới, tránh đổi tiêu chí rồi tuyên bố cải thiện từ một tỷ lệ chung.
