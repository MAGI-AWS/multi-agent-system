# Multi-Agent IaC API

API dùng FastAPI và Uvicorn cho pipeline `Planner → Write & Check → Reviewer → Draw`. Orchestrator lưu tiến trình, chờ câu trả lời khi cần và giới hạn hai lượt sửa. Planner chốt yêu cầu, DoD và thiết kế. Writer trả tham số có kiểu, renderer xuất `main.tf`. Reviewer đối chiếu cấu hình đã đọc từ chính file đó với DoD. Lỗi chọn subnet quay về Planner, lỗi tham số quay về Writer. Tool draw.io xuất sơ đồ từ cấu hình đã qua Review. Catalog hỗ trợ VPC/subnet IPv4 cô lập, một EC2 cô lập và một S3 private trong các region liệt kê trong [catalog](iac_agent/catalog.py).

## Cài đặt

Từ `multi-agent-system/`, dùng Python 3.12.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Chạy pipeline độc lập

Từ `multi-agent-system/`, dùng Python 3.12. Chế độ `fixture` mặc định dùng catalog bài mẫu, không cần API key hay Terraform CLI. Lệnh chạy trực tiếp, không mở cổng HTTP hoặc dùng SQLite.

```bash
python3 -m iac_agent.cli 'Tạo S3 private, cần lấy lại file bị ghi đè.'
```

Kết quả là `WAITING_FOR_INPUT` với `topic: region`. Để thử tiếp, gửi lại prompt cùng câu trả lời:

```bash
python3 -m iac_agent.cli 'Tạo S3 private, cần lấy lại file bị ghi đè.' \
  --answer 'region=Singapore' --out .iac-agent/demo-s3
```

Khi `SUCCEEDED`, thư mục mới có `main.tf`, `requirements.json`, `check-report.json` và `architecture.drawio`. Có thể truyền nhiều `--answer TOPIC=VALUE` khi có nhiều câu hỏi. Bỏ `--out` để chỉ xem JSON kết quả. Lệnh dùng cùng cấu hình provider và validator như API. `FAILED` trả exit code `1`, lỗi tham số hoặc cấu hình trả `2`.

## Chạy API

Từ thư mục `multi-agent-system/`, chạy với Python 3.12:

```bash
python3 -m iac_agent
```

Server nghe ở `http://127.0.0.1:8000` và lưu run cùng nội dung artifact trong `.iac-agent/runs.sqlite`. Dùng `--out` của CLI để xuất artifact thành các file local. Chế độ mặc định `fixture` dùng bộ đọc câu mẫu offline. Để dùng từ app local tại origin khác, đặt `IAC_ALLOWED_ORIGIN=http://localhost:5173`. Nếu cấu hình `IAC_API_TOKEN`, các endpoint run và artifact cần header `Authorization: Bearer <token>`. API local dùng một tiến trình trên mỗi database.

```bash
curl -sS http://127.0.0.1:8000/api/v1/runs \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: sample-run-1' \
  -d '{"text":"Tạo S3 private, cần lấy lại file bị ghi đè."}'
```

| Endpoint | Dùng khi |
| --- | --- |
| `GET /healthz` | Kiểm tra API đang lắng nghe. |
| `POST /api/v1/runs` | Gửi `{"text":"..."}`. Nhận `202` cùng `run_id`. |
| `GET /api/v1/runs/{id}` | Poll tiến trình. `WAITING_FOR_INPUT` có `question_set`. `SUCCEEDED` có báo cáo và link artifact. `FAILED` có mã lỗi, và báo cáo nếu đã đến Reviewer. |
| `POST /api/v1/runs/{id}/answers` | Gửi `question_set_id`, `expected_run_version` và `answers`. Run tự chạy tiếp. |
| `GET /api/v1/runs/{id}/artifacts/{filename}` | Tải file có tên trong snapshot thành công, hoặc `terraform.zip`. |

Ví dụ gửi câu trả lời từ snapshot `WAITING_FOR_INPUT`:

```json
{
  "question_set_id": "<question_set.id>",
  "expected_run_version": 3,
  "answers": [{"question_id": "region", "value": "Singapore"}]
}
```

Đọc `run_version` từ snapshot mới nhất. Bản câu hỏi cũ trả `409`. App có thể gửi `Idempotency-Key` cho mỗi thao tác ghi để retry an toàn. Artifact gồm Terraform HCL (`main.tf`), yêu cầu và DoD, thiết kế, báo cáo, manifest và `architecture.drawio`. Các run đã hoàn thành trước khi đổi định dạng vẫn trả file đã lưu. [Cú pháp Terraform HCL](https://developer.hashicorp.com/terraform/language/syntax/configuration)

## Chọn provider và workflow

| Provider | Cấu hình |
| --- | --- |
| `fixture` | Mặc định, chạy offline. |
| `openai-compatible` | Đặt `IAC_LLM_PROVIDER=openai-compatible`, `IAC_LLM_BASE_URL` là URL gốc của API (ví dụ `https://llm.example.com/v1`) và `IAC_MODEL_ID`. Adapter gọi `POST /chat/completions`. Đặt `IAC_LLM_API_KEY` nếu API dùng Bearer token. Nếu endpoint không hỗ trợ `response_format`, đặt `IAC_LLM_JSON_MODE=0`. Model vẫn cần trả JSON theo schema. |
| `deepseek` | Đặt `DEEPSEEK_API_KEY` và `IAC_LLM_PROVIDER=deepseek`. `IAC_MODEL_ID` mặc định `deepseek-flash`, có thể đổi sang model hỗ trợ JSON mode. [DeepSeek JSON Output](https://api-docs.deepseek.com/guides/json_mode/) |
| `bedrock` | Cài `pip install -r requirements-bedrock.txt`. Đặt `IAC_LLM_PROVIDER=bedrock`, `AWS_REGION` và `IAC_MODEL_ID` là model ID hoặc inference profile hỗ trợ Converse. Dùng AWS credential chain với quyền gọi model. [Bedrock Converse](https://docs.aws.amazon.com/boto3/latest/reference/services/bedrock-runtime/client/converse.html) |

Các vai dùng adapter chung do cấu hình chọn lúc khởi động. Provider dùng giao thức riêng có thể đi qua một gateway OpenAI-compatible hoặc thêm adapter theo giao diện `Model.generate` trong `iac_agent/providers.py`.

Chọn workflow bằng `IAC_WORKFLOW`. `python` là mặc định. Sau khi cài `pip install -r requirements-langgraph.txt`, đặt `IAC_WORKFLOW=langgraph` để chạy thiết kế của Planner, Write & Check, Reviewer và Export bằng LangGraph. Hai engine dùng chung các node. API lưu checkpoint yêu cầu trong SQLite.

Để bật Bedrock Guardrails cho input, cài `requirements-bedrock.txt` và đặt cả `IAC_BEDROCK_GUARDRAIL_ID` lẫn `IAC_BEDROCK_GUARDRAIL_VERSION`, cùng AWS region và quyền `bedrock:ApplyGuardrail`. Có thể kết hợp guardrail với DeepSeek. Để bật Langfuse, cài `requirements-langfuse.txt`, cấu hình các key của Langfuse và đặt `IAC_LANGFUSE=1`. Trace chỉ gửi metadata của run và các bước.

## Profile kiểm tra

- `catalog` đọc lại `main.tf`, chạy preflight và các quy tắc DoD trên artifact. Đây là mặc định cho `fixture` và có thể chọn rõ bằng `IAC_VALIDATION=catalog` khi thử model thật.
- `terraform` là mặc định khi dùng model thật. Profile này chặn xuất artifact nếu `terraform init`/`validate` không đạt. Validator dùng AWS provider `6.36.0`, lockfile và filesystem mirror do người vận hành chuẩn bị.
- Báo cáo ghi các kiểm tra được chạy và các mục `SKIPPED`. TFLint, Checkov và smoke test AWS là các mốc tích hợp tiếp theo. Reviewer hiện dùng các quy tắc bắt buộc của catalog cho mạng cô lập, EC2, S3 và yêu cầu đã chốt. Terraform CLI chỉ chạy `init` và `validate`.

Tạo mirror một lần ở môi trường có kết nối mạng, từ thư mục dự án:

```bash
mkdir -p .iac-agent/validator .iac-agent/provider-mirror
cat > .iac-agent/validator/main.tf <<'TF'
terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "= 6.36.0"
    }
  }
}
TF
terraform -chdir=.iac-agent/validator providers lock
terraform -chdir=.iac-agent/validator providers mirror "$PWD/.iac-agent/provider-mirror"

export IAC_PROVIDER_MIRROR="$PWD/.iac-agent/provider-mirror"
export IAC_PROVIDER_LOCKFILE="$PWD/.iac-agent/validator/.terraform.lock.hcl"
IAC_VALIDATION=terraform python3 -m iac_agent
```

Dùng `IAC_TERRAFORM_BIN` nếu Terraform nằm ngoài `PATH`. Run kiểm tra tĩnh lấy provider từ mirror, dùng thư mục tạm và môi trường subprocess đã lọc.

## Chạy trên máy chủ

Chạy một tiến trình API cho mỗi database SQLite. Đặt `IAC_DATABASE` trỏ đến tệp trên ổ đĩa persistent mà tài khoản chạy dịch vụ có quyền ghi. Đặt `IAC_API_TOKEN` trong cấu hình bí mật của service và cấu hình `IAC_ALLOWED_ORIGIN` nếu frontend gọi từ origin khác. API nghe ở `127.0.0.1`. Đặt reverse proxy HTTPS trên cùng máy trước API nếu cần truy cập từ bên ngoài.

Cài dependency và chuẩn bị mirror cùng lockfile cho đúng nền tảng của máy chủ. Trong service manager, đặt thư mục làm việc là `multi-agent-system/`, chạy `.venv/bin/python -m iac_agent --port 8000`, và cấu hình `IAC_VALIDATION=terraform`, `IAC_PROVIDER_MIRROR`, `IAC_PROVIDER_LOCKFILE` cùng các biến của model đã chọn. Nếu Terraform nằm ngoài `PATH` của service, dùng đường dẫn tuyệt đối trong `IAC_TERRAFORM_BIN`. Sau khi start, gọi `GET /healthz`, rồi thử endpoint run bằng ví dụ S3 ở trên với header `Authorization: Bearer <token>`.

Với gói tải về đã qua profile `terraform`, chạy `terraform init` và `terraform plan` từ thư mục giải nén với AWS credentials và các biến được khai báo trong `main.tf` (ví dụ `ami_id` nếu mẫu EC2 có biến đó). Người dùng xem plan và chạy `terraform apply` trong môi trường đích.

## Test

Chạy unit test của pipeline và adapter độc lập với HTTP server:

```bash
python3 -m unittest discover -s tests -k WorkflowTests -v
python3 -m unittest discover -s tests -k ProviderTests -v
```

Chạy thêm test HTTP local và CLI:

```bash
python3 -m unittest discover -s tests -v
```

Bộ test có luồng HTTP local, create/poll/resume, idempotency, tải artifact, adapter model dùng response giả lập và ca Reviewer chặn cấu hình không đạt DoD.
