.PHONY: save branch rollback backup setup build start stop check browser-check data-backup public-data public-check public-check-offline public-workflow public-deps standard-data terminology-data clinical-data records-browser continuity-browser loinc-browser

PUBLIC_PYTHON := ai-ascend-qwen/.venv/bin/python
ONCOLOGY_PYTHON := .runtime/oncology/venv/bin/python
ONCOLOGY_STUDY ?= both
ONCOLOGY_ARGS ?=
.PHONY: oncology-data oncology-deps oncology-images oncology-verify oncology-check oncology-browser oncology-receipts oncology-report batch-browser project-check project-browser project-oncology project-spaces-check project-spaces-browser project-studies-check

.PHONY: model-install model-serve model-start model-stop model-check model-api-check learning-check
model-install model-serve model-start model-stop:
	$(PUBLIC_PYTHON) scripts/governance_model.py $(patsubst model-%,%,$@)

learning-check:
	bash scripts/oncology_browser.sh learning

model-api-check:
	bash scripts/oncology_browser.sh api-check

model-check:
	PILOT_MAPPING_CONFIG="$(CURDIR)/.runtime/governance-model/local.json" CHECK_LOCAL_MODEL=1 $(MAKE) project-spaces-check project-spaces-browser learning-check

save:
	bash scripts/save.sh

branch:
	bash scripts/branch.sh

rollback:
	bash scripts/rollback.sh

backup:
	bash scripts/push.sh

standard-data:
	python3 backend-python/app/lab_reference.py

terminology-data:
	$(PUBLIC_PYTHON) -B scripts/terminology_data.py

clinical-data:
	$(PUBLIC_PYTHON) -B scripts/terminology_data.py --clinical

loinc-browser:
	bash scripts/oncology_browser.sh loinc

continuity-browser:
	bash scripts/oncology_browser.sh continuity

setup:
	bash scripts/setup-dev.sh

build:
	bash scripts/build.sh

start:
	bash scripts/start.sh

stop:
	bash scripts/stop.sh

check:
	bash scripts/check.sh

browser-check:
	bash -c 'source scripts/toolchain-env.sh && ai-ascend-qwen/.venv/bin/python scripts/browser-check.py'

data-backup:
	python3 scripts/data-backup.py backup

# Public downloads and their derived fixtures are separate from the offline regression suite.
public-deps:
	@test -x $(PUBLIC_PYTHON) || { echo '请先执行 make setup'; exit 1; }
	@$(PUBLIC_PYTHON) -c 'import xlwt' 2>/dev/null || $(PUBLIC_PYTHON) -m pip install -r tests/fixtures/public/requirements.txt

public-data: public-deps
	$(PUBLIC_PYTHON) scripts/public_fixtures.py

public-check: public-deps
	bash -c 'source scripts/toolchain-env.sh && $(PUBLIC_PYTHON) -u scripts/public-check.py'

public-check-offline:
	bash -c 'source scripts/toolchain-env.sh && $(PUBLIC_PYTHON) -u scripts/public-check.py --offline'

public-workflow:
	bash -c 'source scripts/toolchain-env.sh && $(PUBLIC_PYTHON) -u scripts/public-check.py --offline --workflow-only'

project-check:
	bash -c 'source scripts/toolchain-env.sh && $(PUBLIC_PYTHON) -u scripts/project_check.py'

.PHONY: research-variables-check research-variables-browser
research-variables-check:
	bash -c 'source scripts/toolchain-env.sh && $(PUBLIC_PYTHON) -u scripts/variable_check.py $(VARIABLE_ARGS)'

research-variables-browser:
	bash scripts/oncology_browser.sh variables

project-spaces-check:
	bash -c 'source scripts/toolchain-env.sh && $(PUBLIC_PYTHON) -u scripts/project_spaces_check.py'

project-studies-check:
	bash -c 'source scripts/toolchain-env.sh && $(PUBLIC_PYTHON) -u scripts/project_studies_check.py'

project-spaces-browser:
	bash scripts/oncology_browser.sh spaces

records-browser:
	bash scripts/oncology_browser.sh records

project-browser:
	bash scripts/oncology_browser.sh projects

project-oncology:
	bash -c 'source scripts/toolchain-env.sh && $(PUBLIC_PYTHON) -u scripts/project_oncology.py --study "$(ONCOLOGY_STUDY)"'

# Large, optional public research data. These downloads never run as part of make check.
oncology-data:
	$(PUBLIC_PYTHON) scripts/oncology_fetch.py

oncology-deps:
	@mkdir -p .runtime/oncology
	@if command -v uv >/dev/null; then \
		test -x $(ONCOLOGY_PYTHON) || uv venv --python 3.12 .runtime/oncology/venv; \
		uv pip install --python $(ONCOLOGY_PYTHON) -r tests/fixtures/oncology/requirements.txt; \
	else \
		test -x $(ONCOLOGY_PYTHON) || $(PUBLIC_PYTHON) -m venv .runtime/oncology/venv; \
		$(ONCOLOGY_PYTHON) -m pip install -r tests/fixtures/oncology/requirements.txt; \
	fi

oncology-images: oncology-data oncology-deps
	$(ONCOLOGY_PYTHON) -u scripts/oncology_images.py --index $(ONCOLOGY_ARGS)
	$(ONCOLOGY_PYTHON) -u scripts/oncology_pixels.py

oncology-verify:
	$(PUBLIC_PYTHON) scripts/oncology_fetch.py --offline
	$(ONCOLOGY_PYTHON) -u scripts/oncology_pixels.py --force

oncology-check:
	bash -c 'source scripts/toolchain-env.sh && $(PUBLIC_PYTHON) -u scripts/oncology_check.py --study "$(ONCOLOGY_STUDY)"'

oncology-browser:
	bash scripts/oncology_browser.sh "$(ONCOLOGY_STUDY)"

oncology-receipts:
	$(PUBLIC_PYTHON) -u scripts/oncology_receipts.py --study "$(ONCOLOGY_STUDY)" $(ONCOLOGY_ARGS)

oncology-report:
	$(PUBLIC_PYTHON) scripts/oncology_report.py $(ONCOLOGY_ARGS)

batch-browser:
	bash scripts/oncology_browser.sh batches
