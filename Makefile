PYTHON ?= python3
IOS_PYTHON ?= python3.15
FAMILY ?= iphone
IOS := .venv-ios/bin
BRIEFCASE := $(IOS)/python -m briefcase
PROJECT := build/whiplet/ios/xcode/Whiplet.xcodeproj/project.pbxproj

.PHONY: help ios project build ipa smoke xcode test test-ui test-ios desktop editor

help:
	@echo "make ios        Build and run in the default iOS simulator"
	@echo "make smoke      Build and verify startup on a fresh temporary simulator"
	@echo "make xcode      Prepare and open the generated project"
	@echo "make ipa        Build an unsigned iPhone and iPad IPA for local signing"
	@echo "make test       Run unit, integration and host-side iOS tests"
	@echo "make test-ios   Build, smoke test and run the embedded suite (FAMILY=iphone or ipad)"
	@echo "make test-ui    Run the Playwright browser tests"
	@echo "make desktop    Start the local development window"
	@echo "make editor     Rebuild the bundled editor and third-party notices"

.venv-ios/.ready: requirements-build.txt
	$(IOS_PYTHON) -c 'import sys; assert sys.platform == "darwin" and sys.version_info[:2] == (3, 15), "Use CPython 3.15 on macOS"'
	$(IOS_PYTHON) -m venv .venv-ios
	$(IOS)/python -m pip install -r requirements-build.txt
	touch $@

project: .venv-ios/.ready
	@if test -f "$(PROJECT)"; then \
		$(BRIEFCASE) update iOS $(BRIEFCASE_FLAGS); \
	else \
		$(BRIEFCASE) create iOS $(BRIEFCASE_FLAGS); \
	fi
	$(IOS)/python tools/privacy.py

build: project
	$(BRIEFCASE) build iOS

ipa: project
	$(IOS)/python -m tools.device_ipa

ios: build
	$(BRIEFCASE) run iOS

smoke: project
	$(IOS)/python tools/simulator_smoke.py --family "$(FAMILY)" --build --screenshot

test-ios: project
	mkdir -p build/diagnostics
	@folder=$$(mktemp -d "build/diagnostics/$(FAMILY).XXXXXX") && \
		echo "Saving simulator diagnostics in $$folder" && \
		$(IOS)/python tools/simulator_smoke.py --family "$(FAMILY)" --build --test --diagnostics "$$folder"

xcode: build
	$(BRIEFCASE) open iOS

test:
	PYTHONPATH=src $(PYTHON) -m unittest discover -s tests -t . -v

test-ui:
	PYTHONPATH=src $(PYTHON) -m unittest discover -s tests/ui -v

desktop:
	PYTHONPATH=src $(PYTHON) -m tools.desktop

editor:
	cd ui && npm ci && npm run build
