# LLM-Lesung — common operations. See README.md for details.

.PHONY: setup backup-db pipeline pipeline-all redteam redteam-all review serve dev build test \
        gg-build gg-run gg-score gg-report gg-eval \
        eval-fetch eval-synth eval-lint eval-export eval-run eval-report eval-review eval-combine \
        eval-batches eval-select \
        infra-up infra-ip infra-down deploy push-db push-eval push-operator push-highlights pull-feedback pull-logs ssh-ec2 dockerlogs

# --- Local: app + pipeline runs ----------------------------------------------
LIMIT ?= 5
# BILL=21/1234 (or "21/1234,21/5") restricts pipeline, redteam and review to these Drucksachen.
BILL ?=
BILL_ARGS = $(if $(BILL),--bill $(BILL),)
# BESTANDSRECHT=on|off overrides BESTANDSRECHT_CONTEXT for one run,
# BATCHED=on|off BATCHED_ANALYSIS.
# FORCE=on analyzes every selected bill, due or not (narrow it with BILL or LIMIT).
# DB=dev points every local target at data/dev.db and its runs at data/pipeline/runs-dev/
# (the server too: make dev DB=dev); backup-db skips it, push-db refuses it.
DB ?=
ifneq ($(DB),)
export LLM_LESUNG_DB     := data/$(DB).db
export PIPELINE_RUNS_DIR := data/pipeline/runs-$(DB)
endif
BESTANDSRECHT ?=
BATCHED ?=
PIPELINE_ARGS = $(if $(filter on,$(BESTANDSRECHT)),--bestandsrecht,) \
                $(if $(filter off,$(BESTANDSRECHT)),--no-bestandsrecht,) \
                $(if $(filter on,$(BATCHED)),--batched,) \
                $(if $(filter off,$(BATCHED)),--no-batched,) \
                $(if $(filter on,$(OUTDATED_PROMPT)),--outdated-prompt,) \
                $(if $(filter on,$(FORCE)),--force,)
REDTEAM_ARGS = $(if $(filter on,$(OUTDATED_PROMPT)),--outdated-prompt,) \
               $(if $(filter on,$(FORCE)),--force,)

setup:            ## install backend + frontend deps
	uv sync
	cd frontend && npm install

backup-db:        ## copy the database to data/backups/llm-lesung-<stamp>.db
ifneq ($(DB),)
	@echo "DB=$(DB): no backup of $(LLM_LESUNG_DB)."
else
	uv run python -c "from backend import db; print(db.backup() or 'No database yet.')"
endif

pipeline: backup-db ## analyze at most LIMIT due bills (default 5), e.g. make pipeline LIMIT=20 [OUTDATED_PROMPT=on] [BATCHED=off] [BESTANDSRECHT=on] [FORCE=on] [BILL=21/1234] [DB=dev]
	uv run python -m backend.pipeline --limit $(LIMIT) $(PIPELINE_ARGS) $(BILL_ARGS)

pipeline-all: backup-db ## analyze the full legislative period (~340 bills, ~$$45)
	uv run python -m backend.pipeline $(PIPELINE_ARGS)

redteam: backup-db ## red-team LIMIT stored bills (default 5), one Claude call each
	uv run python -m backend.redteam_pipeline --limit $(LIMIT) $(REDTEAM_ARGS) $(BILL_ARGS)

redteam-all: backup-db ## red-team every stored bill whose pass is missing or whose Entwurf changed [OUTDATED_PROMPT=on]
	uv run python -m backend.redteam_pipeline $(REDTEAM_ARGS)

# REVIEW_ARGS="--min-severity hoch" or BILL=21/1234 chooses the bills.
REVIEW_ARGS ?=
review:           ## review the findings of LIMIT analyzed bills (default 5) into the run folder, one Claude call each
	uv run python -m backend.review_pipeline --limit $(LIMIT) $(REVIEW_ARGS) $(BILL_ARGS)

locate-quotes:    ## find page and context of the stored findings' quotes (free, no Claude call)
	uv run python -m backend.locate_quotes

serve: build      ## build frontend and serve app on http://localhost:8000
	uv run uvicorn backend.server:app --port 8000

dev:              ## backend with reload + vite dev server (hot reload)
	uv run uvicorn backend.server:app --reload --port 8000 & cd frontend && npm run dev

build:            ## production frontend build
	cd frontend && npm run build

test:             ## run the backend test suite
	uv run pytest

# --- Eval: test set (eval/README.md) -----------------------------------------
eval-fetch:       ## download the pinned Drucksache texts and the law archive into eval/testset/texts/, then generate the synthetic drafts
	uv run python -m eval.testset fetch
eval-synth:       ## regenerate the synthetic drafts and pin their new hashes (after editing an injection)
	uv run python -m eval.testset synth --pin
eval-lint:        ## check the test set: schema, text hashes, anchors, splits, canary (free, offline)
	uv run python -m eval.testset lint
eval-export:      ## one JSONL sample per document -> data/testset/export/ (free, offline)
	uv run python -m eval.testset export

# --- Eval: harness, Lektor or red-team pass on the pinned drafts (eval/README.md) --
EVAL_TASK  ?= lektor
EVAL_CASES ?=
EVAL_SPLIT ?= all
EVAL_ONLY  ?=
EVAL_TAG   ?=
EVAL_EFFORT ?=
EVAL_TURNS  ?=
EVAL_CONTEXT ?=
EVAL_ORACLE  ?=
EVAL_BE      ?=
EVAL_RETRIEVED ?=
EVAL_SOURCE ?=
EVAL_MAX_CHARS ?=
EVAL_PIPELINE ?=
EVAL_BATCHED_ABOVE ?=
EVAL_BEFORE_COMBINING ?=
EVAL_ARGS   = --task $(EVAL_TASK) $(if $(EVAL_CASES),--cases $(EVAL_CASES),) \
              $(if $(EVAL_TAG),--tag $(EVAL_TAG),) \
              $(if $(EVAL_CONTEXT),--context $(EVAL_CONTEXT),) \
              $(if $(EVAL_ORACLE),--oracle,) \
              $(if $(EVAL_BE),--beschlussempfehlung,) \
              $(if $(EVAL_RETRIEVED),--retrieved,) \
              $(if $(EVAL_EFFORT),--effort $(EVAL_EFFORT),) \
              $(if $(EVAL_TURNS),--max-turns $(EVAL_TURNS),) \
              $(if $(EVAL_MAX_CHARS),--max-input-chars $(EVAL_MAX_CHARS),) \
              $(if $(EVAL_PIPELINE),--pipeline $(EVAL_PIPELINE),) \
              $(if $(EVAL_BATCHED_ABOVE),--batched-above $(EVAL_BATCHED_ABOVE),)

eval-run:         ## run EVAL_TASK (lektor|exploit) on the test-set drafts and score (costs money, one call per draft)
	uv run python -m eval.harness run $(EVAL_ARGS) --split $(EVAL_SPLIT) \
		$(if $(EVAL_ONLY),--only $(EVAL_ONLY),)
eval-report:      ## re-score a harness run -> data/eval/runs/<task>-<tag>/ (free, offline; EVAL_BEFORE_COMBINING=1 also scores the batch findings before combining)
	uv run python -m eval.harness report $(EVAL_ARGS) --split $(EVAL_SPLIT) \
		$(if $(EVAL_BEFORE_COMBINING),--before-combining,)
eval-review:      ## review the Lektor run EVAL_SOURCE (its tag) with the reviewer and score what it leaves (costs money, one call per draft)
	uv run python -m eval.harness review --source $(EVAL_SOURCE) --split $(EVAL_SPLIT) \
		$(if $(EVAL_CASES),--cases $(EVAL_CASES),) $(if $(EVAL_CONTEXT),--context $(EVAL_CONTEXT),) \
		$(if $(EVAL_ONLY),--only $(EVAL_ONLY),)
eval-combine:     ## re-run the combining call on the batch findings of EVAL_SOURCE (a batched run's tag or a run directory) and score (costs money, one call per draft)
	uv run python -m eval.harness combine --from $(EVAL_SOURCE) --split $(EVAL_SPLIT) \
		$(if $(EVAL_CASES),--cases $(EVAL_CASES),) $(if $(EVAL_CONTEXT),--context $(EVAL_CONTEXT),) \
		$(if $(EVAL_ONLY),--only $(EVAL_ONLY),)
eval-batches:     ## parse and prepare the batches of the test-set drafts EVAL_ONLY (else EVAL_CASES/EVAL_SPLIT) -> data/eval/batches/ (free, offline)
	uv run python -m eval.harness batches $(if $(EVAL_ONLY),--docs $(EVAL_ONLY),) \
		$(if $(EVAL_CASES),--cases $(EVAL_CASES),) --split $(EVAL_SPLIT) \
		$(if $(EVAL_RETRIEVED),--retrieved,)
eval-select:      ## score the Bestandsrecht selection against the cases' needed paragraphs (one cheap call per new draft)
	uv run python -m eval.harness select --task $(EVAL_TASK) $(if $(EVAL_CASES),--cases $(EVAL_CASES),) \
		--split $(EVAL_SPLIT) $(if $(EVAL_ONLY),--only $(EVAL_ONLY),)

# --- Eval: GG-recall (eval/README.md) ----------------------------------------
GG_MODEL ?= claude-sonnet-5-5
GG_TAG   ?= $(GG_MODEL)-on
GG_LIMIT ?=

gg-build:         ## download the Grundgesetz and build the test set (free, offline after)
	uv run python -m eval.gg fetch
	uv run python -m eval.gg build

gg-run:           ## ask GG_MODEL every test item via the Claude CLI (costs money)
	uv run python -m eval.gg run --model $(GG_MODEL) --tag $(GG_TAG) \
		$(if $(GG_LIMIT),--limit $(GG_LIMIT),)

gg-score:         ## score the last run mechanically -> data/gg/report-<tag>.html
	uv run python -m eval.gg score --tag $(GG_TAG)

gg-report:        ## re-render a stored score file -> data/gg/report-<tag>.html (free, offline)
	uv run python -m eval.gg report --tag $(GG_TAG)

gg-eval: gg-build gg-run gg-score  ## the whole GG-recall eval end to end

# --- Deployment: AWS (docs/DEPLOYMENT.md) ------------------------------------
-include .env
SSH_KEY := $(patsubst ~/%,$(HOME)/%,$(SSH_KEY))

export TF_VAR_aws_profile         := $(AWS_PROFILE)
export TF_VAR_ssh_public_key_path := $(if $(SSH_KEY),$(SSH_KEY).pub)
export TUNNEL_TOKEN

IMAGE_TAR    = /tmp/llm-lesung-image.tar.gz
REMOTE_TAR   = /app/llm-lesung-image.tar.gz
OPERATOR_JSON = data/operator.json
HIGHLIGHTS_JSON = data/highlights.json

RESOLVE_HOST = HOST=$$(cd infra && terraform output -raw public_ip)
SSH          = ssh -i $(or $(SSH_KEY),$(error SSH_KEY is not set in .env)) ec2-user@$$HOST
SCP          = scp -i $(or $(SSH_KEY),$(error SSH_KEY is not set in .env))

infra-up:         ## provision the AWS instance (terraform apply)
	cd infra && terraform init -input=false && terraform apply

infra-ip:         ## write your current public IPv4 and IPv6 /64 into infra/terraform.tfvars (then: make infra-up)
	@IP="$$(curl -4 -fsS https://ifconfig.me)/32"; \
	sed -i "s|^my_ip .*|my_ip = \"$$IP\"|" infra/terraform.tfvars; \
	echo "my_ip = $$IP"; \
	IP6="$$(curl -6 -fsS --max-time 5 https://ifconfig.me)" || { echo "no IPv6 — my_ipv6 unchanged"; exit 0; }; \
	NET6="$$(python3 -c 'import ipaddress,sys; print(ipaddress.ip_network(sys.argv[1] + "/64", strict=False))' "$$IP6")"; \
	sed -i "s|^my_ipv6 .*|my_ipv6 = \"$$NET6\"|" infra/terraform.tfvars; \
	echo "my_ipv6 = $$NET6"

infra-down:       ## tear down all AWS resources (terraform destroy)
	cd infra && terraform destroy

deploy:           ## build the image locally, ship it to the instance, restart (starts the tunnel if TUNNEL_TOKEN is set)
	@$(RESOLVE_HOST); \
	{ $(MAKE) --no-print-directory pull-logs || echo "Warning: container log not pulled, deploying anyway."; } && \
	docker buildx build --platform linux/amd64 --provenance=false --sbom=false \
		-t llm-lesung:latest --load . && \
	docker save llm-lesung:latest | gzip --rsyncable > $(IMAGE_TAR) && \
	rsync -h --progress --partial -e "ssh -i $(SSH_KEY)" \
		$(IMAGE_TAR) ec2-user@$$HOST:$(REMOTE_TAR) && \
	$(SSH) 'gunzip -c $(REMOTE_TAR) | docker load' && \
	$(SCP) compose.prod.yaml ec2-user@$$HOST:/app/compose.yaml && \
	printf 'COMPOSE_PROFILES=%s\nTUNNEL_TOKEN=%s\n' \
		"$${TUNNEL_TOKEN:+tunnel}" "$$TUNNEL_TOKEN" | \
		$(SSH) 'umask 077 && cat > /app/.env' && \
		{ test ! -f $(OPERATOR_JSON) || $(MAKE) --no-print-directory push-operator; } && \
		{ test ! -f $(HIGHLIGHTS_JSON) || $(MAKE) --no-print-directory push-highlights; } && \
	$(SSH) 'cd /app && docker compose up -d' && \
	echo "Deployed: http://$$HOST$${TUNNEL_TOKEN:+ (tunnel running)}"

push-db:          ## upload data/llm-lesung.db to the instance (atomic, no restart)
	$(if $(DB),$(error push-db uploads data/llm-lesung.db only; unset DB))
	uv run python -c "from backend import db; db.init_db(db.connect())"
	@$(RESOLVE_HOST); \
	rsync -avz -e "ssh -i $(SSH_KEY)" data/llm-lesung.db ec2-user@$$HOST:/app/data/llm-lesung.db.tmp && \
	$(SSH) 'mv /app/data/llm-lesung.db.tmp /app/data/llm-lesung.db' && \
	echo "DB updated."

push-eval:        ## upload data/eval-public as a new release and switch to it atomically (no restart)
	@$(RESOLVE_HOST); REL=$$(date -u +%Y%m%dT%H%M%SZ); \
	test -d data/eval-public || { echo "no data/eval-public"; exit 1; }; \
	$(SSH) 'mkdir -p /app/data/eval-releases' && \
	rsync -az -e "ssh -i $(SSH_KEY)" data/eval-public/ ec2-user@$$HOST:/app/data/eval-releases/$$REL/ && \
	$(SSH) "cd /app/data && ln -sfn eval-releases/$$REL eval-public.tmp && mv -T eval-public.tmp eval-public \
		&& ls -1d eval-releases/* | head -n -3 | xargs -r rm -rf" && \
	echo "Eval release $$REL live (previous releases kept: 2)."

push-operator:    ## upload data/operator.json (Impressum and contact address) to the instance (no restart)
	@$(RESOLVE_HOST); \
	python3 -m json.tool $(OPERATOR_JSON) > /dev/null && \
	rsync -az -e "ssh -i $(SSH_KEY)" $(OPERATOR_JSON) ec2-user@$$HOST:/app/data/operator.json.tmp && \
	$(SSH) 'mv /app/data/operator.json.tmp /app/data/operator.json' && \
	echo "Operator details updated."

push-highlights:  ## upload data/highlights.json (the Fundstücke page) to the instance (no restart)
	@$(RESOLVE_HOST); \
	python3 -m json.tool $(HIGHLIGHTS_JSON) > /dev/null && \
	rsync -az -e "ssh -i $(SSH_KEY)" $(HIGHLIGHTS_JSON) ec2-user@$$HOST:/app/data/highlights.json.tmp && \
	$(SSH) 'mv /app/data/highlights.json.tmp /app/data/highlights.json' && \
	echo "Highlights updated."

pull-feedback:    ## download the reader feedback files into data/feedback/
	@$(RESOLVE_HOST); mkdir -p data/feedback && \
	rsync -avz -e "ssh -i $(SSH_KEY)" ec2-user@$$HOST:/app/data/feedback/ data/feedback/

pull-logs:        ## copy the web container's log into data/logs/ (one file per container, overwritten on each pull)
	@$(RESOLVE_HOST); mkdir -p data/logs && \
	CID=$$($(SSH) 'docker ps -aq --filter label=com.docker.compose.service=web | head -1') && \
	if [ -z "$$CID" ]; then echo "No web container on the instance."; exit 0; fi && \
	CREATED=$$($(SSH) "docker inspect -f '{{.Created}}' $$CID" | sed -E 's/[-:]//g; s/(\.[0-9]+)?Z$$//') && \
	OUT=data/logs/web-$${CREATED}Z.log && \
	$(SSH) "docker logs -t $$CID 2>&1" > $$OUT.tmp && mv $$OUT.tmp $$OUT && \
	echo "Log saved: $$OUT ($$(wc -l < $$OUT) lines)"

ssh-ec2:          ## open a shell on the instance
	@$(RESOLVE_HOST); $(SSH)

dockerlogs:       ## follow the container logs on the instance
	@$(RESOLVE_HOST); $(SSH) 'cd /app && docker compose logs --follow --tail 100'
