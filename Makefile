COMPOSE ?= docker compose
ENV_FILE ?= $(if $(wildcard .env.compose),.env.compose,.env.compose.example)
DC = $(COMPOSE) --env-file $(ENV_FILE)

SERVICES = terraform-mcp aws-api-mcp langfuse-web langfuse-worker langfuse-postgres langfuse-clickhouse langfuse-redis langfuse-minio
.PHONY: up all engine mcp observability langfuse shared-observability build down ps logs config $(SERVICES)
up:
	$(DC) up -d --build
all:
	IAC_TRACE_PROVIDER=langsmith IAC_TRACING=1 $(DC) up -d --build
engine:
	$(DC) up -d --build --no-deps engine
mcp:
	$(DC) up -d terraform-mcp aws-api-mcp
observability:
	IAC_TRACE_PROVIDER=langsmith IAC_TRACING=1 $(DC) up -d --build engine
langfuse:
	IAC_TRACE_PROVIDER=langfuse IAC_TRACING=1 IAC_LANGFUSE=1 $(DC) --profile observability up -d --build
shared-observability:
	$(DC) -f compose.yaml -f compose.shared-observability.yaml up -d --build
$(SERVICES):
	$(DC) up -d $@
build:
	$(DC) build engine
down:
	$(DC) --profile '*' down
ps:
	$(DC) --profile '*' ps
logs:
	$(DC) --profile '*' logs -f --tail=100 $(SERVICE)
config:
	$(DC) --profile '*' config --quiet
	$(DC) -f compose.yaml -f compose.shared-observability.yaml config --quiet
