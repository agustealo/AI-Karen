"""KCON-757: reuse one real authenticated browser contract locally and in release.

The source contract is deliberately narrow: production keeps exact SHA, local
can use only loopback, and both still run genuine model/persistence assertions.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "src/ui_launchers/Karen-AI-Theme/e2e/copilotkit-consumer-boot.spec.ts"


def test_local_mode_requires_explicit_opt_in_and_loopback_only() -> None:
    source = SPEC.read_text(encoding="utf-8")
    assert 'process.env.KAREN_LOCAL_CHAT_ACCEPTANCE === "1"' in source
    assert 'process.env.KAREN_CHAT_BOOT_ACCEPTANCE === "1"' in source
    assert "if (releaseMode && localMode)" in source
    assert 'target.protocol !== "http:"' in source
    assert '["localhost", "127.0.0.1"].includes(target.hostname)' in source
    assert "target.username || target.password" in source
    assert "target.search || target.hash" in source
    assert "!target.port" in source


def test_release_requires_https_and_reviewed_commit() -> None:
    source = SPEC.read_text(encoding="utf-8")
    assert 'target.protocol !== "https:" || target.port !== ""' in source
    assert '/^[0-9a-f]{40}$/i.test(expectedRevision)' in source
    assert 'if (!releaseMode && !localSpecialistMode && !generatedDocumentAcceptance && !taskContinuityAcceptance && !standaloneTaskAcceptance) return;' in source
    assert 'if (localSpecialistMode || generatedDocumentAcceptance || taskContinuityAcceptance || standaloneTaskAcceptance) {' in source
    assert 'const localSpecialistMode = ordinarySpecialistAcceptance && localMode && !releaseMode &&' in source
    assert 'approvedUrl === "http://127.0.0.1:8080"' in source
    assert 'expect(body).toEqual({ status: "ok", revision: expectedRevision });' in source
    assert 'new URL("/api/deployment-revision", target)' in source
    assert "await requireReviewedRevision(page, target)" in source
    assert source.count("await requireReviewedRevision(page, target)") == 11
    standalone = source.split('test("KCON-490C3 local standalone task save survives reload without execution"', 1)[1].split(
        "// KCON-490: real signed-in consumer first turn", 1
    )[0]
    assert standalone.count("await requireReviewedRevision(page, target)") == 2
    assert standalone.index("await requireReviewedRevision(page, target)") < standalone.index("await signInApprovedKaren(")
    assert standalone.index("await verifyDefinition();", standalone.index("const restored =")) < standalone.rindex("await requireReviewedRevision(page, target)")
    assert source.count("await requireReviewedRevision(active, target)") == 1
    isolation = source.index("await expectFreshSpecialistIsolation(page, target, id!")
    postflight = source.index("if (localSpecialistMode) {", isolation)
    assert isolation < postflight < source.index(
        "await requireReviewedRevision(page, target)", postflight
    ) < source.index("await requireLiveCanonicalBackend(page, target)", postflight)


def test_local_reuses_real_first_turn_model_persistence_and_replay_proof() -> None:
    source = SPEC.read_text(encoding="utf-8")
    assert 'const enabled = releaseMode || localMode;' in source
    assert 'test.skip(!enabled,' in source
    assert 'await requireLiveCanonicalBackend(page, target)' in source
    first = source.index(
        'const firstReceipt = await expectVerifiedExecutionReceipt(page, id!, persistedAnswer, approvedSpecialist);'
    )
    replay = source.index(
        'const replayedReceipt = await expectVerifiedExecutionReceipt(page, id!, persistedAnswer, approvedSpecialist);'
    )
    reload = source.index("await page.reload()", first)
    assert first < reload < replay
    assert "expect(replayedReceipt).toEqual(firstReceipt);" in source
    assert 'await composer.press("Enter")' in source
    assert 'observedRunRequests' in source
    assert 'karen.presentation.v1' in source
    assert 'await page.reload()' in source
    assert 'test.use({' in source
    assert 'trace: "off"' in source
    assert 'screenshot: "off"' in source
    assert 'video: "off"' in source
    assert 'page.route(' not in source
    assert 'route.fulfill(' not in source


def test_real_first_turn_requires_generative_response_source_not_metadata_only() -> None:
    from ai_karen_engine.core.expression.gateway import MODEL_GENERATION_RESPONSE_SOURCES

    source = SPEC.read_text(encoding="utf-8")
    assert 'const required = ["actual_provider", "actual_model", "response_source"] as const;' in source
    assert 'const responseSource = (metadata.response_source as string).trim().toLowerCase();' in source
    assert "function isVerifiedGenerativeResponseSource(responseSource: string): boolean" in source
    # Both ordinary and specialist paths must reject invalid receipt sources
    # before assigning verified identity or allowing the poll to succeed.
    branch = source.index("if (specialist ? !matchesApprovedSpecialistReceipt(metadata, specialist) :")
    reject = source.index("!isVerifiedGenerativeResponseSource(responseSource)) return false;", branch)
    verified = source.index("verified = {", reject)
    success = source.index("return true;", verified)
    assert branch < reject < verified < success
    for canonical_source in sorted(MODEL_GENERATION_RESPONSE_SOURCES):
        assert f'"{canonical_source}"' in source
    assert '/(?:^|[_-])(?:unavailable|error|failed|canned|static|replay|memory|tool)(?:[_-]|$)/.test(normalized)' in source
    assert '/(?:^|[_-])(?:model|inference|generation)(?:[_-]|$)/.test(normalized)' in source
    assert 'return metadata.response_source !== "persisted_history";' not in source
    assert 'item.messageId === matching[0].id' in source
    assert 'matching.length !== 1' in source
    assert 'receipts.length !== 1' in source


def test_first_prompt_rich_presentation_replay_is_bound_to_original_assistant() -> None:
    source = SPEC.read_text(encoding="utf-8")
    assert 'let savedAssistantId = "";' in source
    assert "savedAssistantId = reply.id;" in source
    assert 'event.messageId === savedAssistantId' in source
    assert 'event.value?.presentation_id === savedPresentationId' in source
    assert 'expect(matchingPresentations, "The exact presentation must replay once on its original assistant turn")' in source
    assert 'expect(replaySnapshot.threadId).toBe(conversationId)' in source
    assert 'savedEvents.some(event =>' not in source
    assert 'if (!isVerifiedGenerativeResponseSource(responseSource))' in source
    assert 'if (receipts.length > 1) return false;' in source
    assert 'event.messageId === reply.id' in source


def test_first_presentation_is_visible_before_history_poll_or_replay() -> None:
    source = SPEC.read_text(encoding="utf-8")
    # A history-only UI cannot pass the initial send assertion.
    start = source.index('await composer.fill(prompt);', source.index('// Observe the actual SDK send. A retry'))
    sent = source.index('await composer.press("Enter");', start)
    # The hidden responsive rail may mirror the card; only the conversation
    # column establishes first-prompt delivery. Retain the exact-one assertion.
    selector = (
        'const visibleCard = shell.getByTestId("karen-copilot-conversation-column")\n'
        '      .getByTestId(scenario.testId);'
    )
    visible = source.index(selector, sent)
    single = source.index(
        'await expect(visibleCard, "The first prompt must render a live card before transcript inspection")\n'
        '      .toHaveCount(1, { timeout: 30_000 });',
        visible,
    )
    displayed = source.index('await expect(visibleCard).toBeVisible();', single)
    history = source.index('/api/copilotkit/threads/${conversationId}/messages', sent)
    reload = source.index('await page.reload();', history)
    assert sent < visible < single < displayed < history < reload
    assert source.count(selector) == 1


def test_kcon766_first_prompt_browser_timing_is_observed_before_history() -> None:
    source = SPEC.read_text(encoding="utf-8")
    start = source.index("    // Observe the actual SDK send. A retry")
    end = source.index("    // Now independently verify", start)
    first_prompt = source[start:end]
    clock_start = first_prompt.index("const submitStartedAt = await page.evaluate(() => performance.now());")
    submit = first_prompt.index('await composer.press("Enter");')
    visible = first_prompt.index("await expect(visibleCard).toBeVisible();")
    clock_end = first_prompt.index("const visibleAssertedAt = await page.evaluate(() => performance.now());")
    attach = first_prompt.index('await test.info().attach("kcon766-first-prompt-visible-timing"')
    assert clock_start < submit < visible < clock_end < attach
    assert '"submit_to_visible_assertion_ms"' in first_prompt
    assert '"post_assertion_not_first_paint"' in first_prompt
    assert "expect(submitToVisibleAssertionMs).toBeGreaterThanOrEqual(0)" in first_prompt
    assert "toBeLessThan(" not in first_prompt
    assert "/api/copilotkit/threads/" not in first_prompt


def test_kcon767_browser_metric_is_linked_to_verified_presentation_not_untrusted_text() -> None:
    source = SPEC.read_text(encoding="utf-8")
    scenario = source.index("    // Observe the actual SDK send. A retry")
    visible = source.index("await expect(visibleCard).toBeVisible();", scenario)
    history = source.index("/api/copilotkit/threads/${conversationId}/messages", visible)
    verified = source.index("savedCorrelationId = presentation.correlation_id;", history)
    linked = source.index('await test.info().attach("kcon767-correlated-first-prompt-timing"', verified)
    reload = source.index("await page.reload();", linked)
    assert visible < history < verified < linked < reload
    segment = source[verified:linked + 800]
    assert "correlation_id: savedCorrelationId" in segment
    assert "assistant_message_id: savedAssistantId" in segment
    assert "presentation_id: savedPresentationId" in segment
    assert "duration_ms: submitToVisibleAssertionMs" in segment
    assert "savedCorrelationId.length).toBeLessThanOrEqual(128)" in segment
    assert "savedPresentationId.length).toBeLessThanOrEqual(128)" in segment
    assert "model_execution_receipt_present: hasModelExecutionReceipt" in segment
    assert "access_token" not in segment
    assert "prompt:" not in segment


def test_kcon774_local_latency_command_reuses_authenticated_six_scenario_suite() -> None:
    """Real local benchmark reuses the canonical browser harness and analyzer."""
    import json

    root = SPEC.parents[1]
    package = json.loads((root / "package.json").read_text(encoding="utf-8"))
    command = package["scripts"]["test:e2e:latency-local"]
    assert command.startswith(
        "KAREN_LOCAL_LATENCY_BENCHMARK=1 "
        "KAREN_LOCAL_CHAT_ACCEPTANCE=1 KAREN_CHAT_BOOT_ACCEPTANCE=0 "
        "playwright test e2e/copilotkit-consumer-boot.spec.ts"
    )
    assert "--config=e2e/playwright.config.ts" in command
    assert "--project=chromium" in command
    assert '--grep="one first"' in command
    assert "--repeat-each=10" in command
    assert "--workers=1" in command
    assert "&& python ../../../scripts/analyze_karen_latency.py test-results.json" in command
    assert "--require-scenarios='time,weather,search,news,current movies,current movie source table'" in command
    assert "--reporter=" not in command  # Preserve configured JSON output.
    assert "--update-snapshots" not in command
    assert 'test.skip(!enabled,' in SPEC.read_text(encoding="utf-8")
    assert 'const localMode = process.env.KAREN_LOCAL_CHAT_ACCEPTANCE === "1";' in SPEC.read_text(encoding="utf-8")
    assert 'trace: "off"' in SPEC.read_text(encoding="utf-8")
    assert 'screenshot: "off"' in SPEC.read_text(encoding="utf-8")
    assert 'video: "off"' in SPEC.read_text(encoding="utf-8")


def test_kcon774_raw_authenticated_browser_reports_are_ignored() -> None:
    root = SPEC.parents[1]
    ignore = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/test-results.json" in ignore
    assert "/test-results/" in ignore
    assert "/playwright-report/" in ignore
    assert "/e2e/test-results.json" in ignore


def test_kcon776_benchmark_has_zero_retries_and_runs_headless_on_local_machine() -> None:
    """A local benchmark cannot turn a failing real attempt into a passing sample."""
    config = (SPEC.parent / "playwright.config.ts").read_text(encoding="utf-8")
    assert "const localBenchmark = process.env.KAREN_LOCAL_LATENCY_BENCHMARK === '1';" in config
    assert "retries: localBenchmark || settingsAcceptance || navigationAcceptance || fileExplorerAcceptance || pinReadbackAcceptance || cardStudioAcceptance || privateLifecycleAcceptance ? 0 : process.env.CI ? 2 : 0," in config
    assert "headless: localBenchmark || !!process.env.CI," in config
    assert "workers: 1," in config
    assert "['json', { outputFile: 'test-results.json' }]" in config
    assert "KAREN_LOCAL_LATENCY_BENCHMARK=1" in (
        __import__("json").loads((SPEC.parents[1] / "package.json").read_text(encoding="utf-8"))
    )["scripts"]["test:e2e:latency-local"]



def test_kcon774_local_latency_runner_disables_sensitive_recordings_by_default() -> None:
    """The shared browser config must protect credentials even without test.use.

    The local benchmark does real sign-in; a future spec lacking its own
    override must not record a password via trace, video or screenshots.
    """
    config = (SPEC.parent / "playwright.config.ts").read_text(encoding="utf-8")
    assert "const localBenchmark = process.env.KAREN_LOCAL_LATENCY_BENCHMARK === '1';" in config
    assert "const privateBrowserRun = localBenchmark ||" in config
    assert "process.env.KAREN_UX_IDENTITY_REPLAY === 'true' ||" in config
    assert "process.env.KAREN_SEARCH_ACCEPTANCE_REQUIRED === 'true' ||" in config
    assert "const cardStudioAcceptance = process.env.KAREN_CARD_STUDIO_VISUAL_ACCEPTANCE === 'true';" in config
    private_modes = config.split("const privateBrowserRun = localBenchmark ||", 1)[1].split(";", 1)[0]
    for required in ("settingsAcceptance", "fileExplorerAcceptance", "pinReadbackAcceptance", "cardStudioAcceptance", "privateLifecycleAcceptance"):
        assert required in private_modes
    assert "const pinReadbackAcceptance = process.env.KAREN_PIN_READBACK_ACCEPTANCE === '1';" in config
    assert "reporter: settingsAcceptance || navigationAcceptance || fileExplorerAcceptance || pinReadbackAcceptance" in config
    assert "screenshot: privateBrowserRun ? 'off' : 'only-on-failure'," in config
    assert "video: privateBrowserRun\n      ? 'off'" in config
    assert "trace: privateBrowserRun\n      ? 'off'" in config
    assert "process.env.KAREN_E2E_CAPTURE_VIDEO === 'true'" in config
    assert "retries: localBenchmark || settingsAcceptance || navigationAcceptance || fileExplorerAcceptance || pinReadbackAcceptance || cardStudioAcceptance || privateLifecycleAcceptance ? 0 : process.env.CI ? 2 : 0," in config
    assert "headless: localBenchmark || !!process.env.CI," in config
    assert "['json', { outputFile: 'test-results.json' }]" in config

    # The local six-scenario runner must activate this protection while
    # preserving the real-model, single-worker, repeated-run contract.
    import json

    package = json.loads((SPEC.parents[1] / "package.json").read_text(encoding="utf-8"))
    runner = package["scripts"]["test:e2e:latency-local"]
    assert runner.startswith("KAREN_LOCAL_LATENCY_BENCHMARK=1 ")
    assert "--repeat-each=10 --workers=1" in runner
    assert "&& python ../../../scripts/analyze_karen_latency.py test-results.json" in runner



def test_kcon776_ci_lists_real_six_by_ten_local_benchmark_without_credentials() -> None:
    """Main Quality Gate must discover real Playwright cases, not just grep code."""
    workflow = (ROOT / ".github/workflows/main-quality-gate.yml").read_text(
        encoding="utf-8"
    )
    title = (
        "      - name: Prove local latency suite selects exactly sixty "
        "headless first-prompt cases"
    )
    assert workflow.count(title) == 1
    frontend = workflow.split("  frontend-quality:", 1)[1].split(
        "\n  deployment-contract:", 1
    )[0]
    assert frontend.index("Install frontend dependencies reproducibly") < frontend.index(
        title.strip()
    )
    step = frontend.split(title, 1)[1].split(
        "\n      - name: Build production frontend", 1
    )[0]
    for required in (
        'KAREN_LOCAL_LATENCY_BENCHMARK: "1"',
        'KAREN_LOCAL_CHAT_ACCEPTANCE: "1"',
        'KAREN_CHAT_BOOT_ACCEPTANCE: "0"',
        "KAREN_BASE_URL: http://127.0.0.1:8080",
        "kcon776-list@example.invalid",
        "npx playwright test e2e/copilotkit-consumer-boot.spec.ts",
        "--config=e2e/playwright.config.ts --project=chromium",
        '--grep="one first" --repeat-each=10 --workers=1 --list',
        "Number(total[1]) !== 60",
        "Number(total[2]) !== 1",
        "if (count !== 10)",
    ):
        assert required in step
    assert "secrets." not in step
    assert "route.fulfill(" not in step
    assert "KAREN_UX_PASSWORD: not-a-real-credential" in step
    assert "test:e2e:latency-local" in (
        __import__("json").loads(
            (SPEC.parents[1] / "package.json").read_text(encoding="utf-8")
        )["scripts"]
    )


def test_kcon776_vitest_checks_actual_resolved_local_and_normal_playwright_config() -> None:
    fixture = (
        SPEC.parents[1] / "tests/chat/KarenLocalLatencyPlaywrightConfig.test.ts"
    ).read_text(encoding="utf-8")
    for required in (
        'await import("../../e2e/playwright.config")',
        'loadBrowserConfig("local", true)',
        'loadBrowserConfig("terminal")',
        'loadBrowserConfig("ci")',
        'expect(config.use?.headless).toBe(true)',
        'expect(config.retries).toBe(0)',
        'expect(config.workers).toBe(1)',
        'expect(config.use?.video).toBe("off")',
        'expect(config.use?.trace).toBe("off")',
        'expect(config.use?.screenshot).toBe("off")',
        'expect(config.retries).toBe(2)',
        'expect(config.use?.headless).toBe(false)',
    ):
        assert required in fixture


def test_kcon770_failure_acceptance_requires_operator_fault_and_private_evidence() -> None:
    source = SPEC.read_text(encoding="utf-8")
    assert 'process.env.KAREN_KCON770_FAULT_ACCEPTANCE === "1"' in source
    assert 'process.env.KAREN_KCON770_FAILURE_PROMPT?.trim()' in source
    assert 'test.skip(!kcon770FaultAcceptance' in source
    assert 'authorized backend failure stays honest after authenticated reload' in source
    assert 'await requireReviewedRevision(page, target)' in source
    assert 'await requireLiveCanonicalBackend(page, target)' in source
    assert 'await signInApprovedKaren(page,' in source
    assert 'expect(runRequests, "Failure must not retry the submitted turn automatically").toHaveLength(1)' in source
    assert 'await assertNoFalseSuccess()' in source
    assert 'await page.reload()' in source
    assert 'process.env.KAREN_KCON770_PRIVATE_EVIDENCE === "1"' in source
    assert 'expect(process.env.CI, "Private error screenshot must never run in hosted CI").not.toBe("true")' in source
    assert 'await alert.screenshot({' in source
    assert 'page.route(' not in source
    assert 'route.fulfill(' not in source


def test_arm05c5b_private_participation_acceptance_suppresses_failure_context() -> None:
    config = (SPEC.parent / "playwright.config.ts").read_text(encoding="utf-8")
    assert "const participationAcceptance = process.env.KAREN_SPECIALIST_PARTICIPATION_ACCEPTANCE === 'true';" in config
    assert "const inboxAcceptance = process.env.KAREN_COMMS_INBOX_ACCEPTANCE === 'true';" in config
    assert "const generatedDocumentAcceptance = process.env.KAREN_GENERATED_DOCUMENT_ACCEPTANCE === 'true';" in config
    assert "const feedbackAcceptance = process.env.KAREN_COPILOTKIT_FEEDBACK_ACCEPTANCE_REQUIRED === 'true';" in config
    assert "const historyAcceptance = process.env.KAREN_HISTORY_ACCEPTANCE_REQUIRED === 'true';" in config
    assert "const firstRunBrowserAcceptance = process.env.KAREN_SMOKE_FIRST_RUN_BROWSER_PROOF === 'true';" in config
    assert "const privateLifecycleAcceptance = participationAcceptance || inboxAcceptance || generatedDocumentAcceptance || historyAcceptance || feedbackAcceptance || kexpAcceptance || standaloneTaskAcceptance || firstRunBrowserAcceptance;" in config
    assert "process.env.KAREN_KEXP_RETRY_ACCEPTANCE_REQUIRED === 'true'" in config
    assert "process.env.KAREN_KEXP_CONTENT_ACCEPTANCE_REQUIRED === 'true'" in config
    retries = config.split("retries:", 1)[1].split("\n", 1)[0]
    assert "privateLifecycleAcceptance ? 0" in retries
    private_run = config.split("const privateBrowserRun =", 1)[1].split(";", 1)[0]
    assert "privateLifecycleAcceptance" in private_run
    assert "if (privateLifecycleAcceptance) process.env.PLAYWRIGHT_NO_COPY_PROMPT = '1';" in config
    assert "preserveOutput: privateLifecycleAcceptance ? 'never' : 'always'," in config
    reporter = config.split("reporter:", 1)[1].split("use:", 1)[0]
    assert "privateLifecycleAcceptance" in reporter.split("?", 1)[0]
    assert "? [['list']]" in reporter


def test_task_continuity_reuses_approved_canonical_browser_and_receipt_contract() -> None:
    source = SPEC.read_text(encoding="utf-8")
    assert 'process.env.KAREN_TASK_CONTINUITY_ACCEPTANCE === "1"' in source
    guard = source.split("\nif (taskContinuityAcceptance && (", 1)[1].split(")) throw", 1)[0]
    for required in (
        "!localMode", "releaseMode", "authState", "personalContextAcceptance",
        "kcon770FaultAcceptance", "generatedDocumentAcceptance",
        'process.env.KAREN_SANITIZED_ACCOUNT !== "true"',
        'approvedUrl !== "http://127.0.0.1:8080"',
        "!expectedRevision", "!approvedEmail", "!approvedPassword",
        "KAREN_SPECIALIST_ORDINARY_CHAT_ACCEPTANCE", "VERCEL_AUTOMATION_BYPASS_SECRET",
    ):
        assert required in guard
    branch = source.split("if (taskContinuityAcceptance) {", 1)[1].split("const repeatsOldBiography", 1)[0]
    assert 'const answer = await runPersonalTurn("You choose.");' in branch
    assert 'const project = "Kestrel-" + crypto.randomUUID();' in branch
    assert "lines.length === 4" in branch
    assert "lines[0] === `Project: ${project}`" in branch
    assert "Theme: (forest|ocean)" in branch
    assert 'expectVerifiedExecutionReceipt(page, id!, clarification)' in branch
    assert 'expectVerifiedExecutionReceipt(page, id!, answer)' in branch
    assert "observedRunRequests.length - initialRunCount).toBe(2)" in branch
    assert 'taskContinuationProof = { clarification, clarificationReceipt, answer, receipt };' in branch
    assert "firstReceipt.runtimeRequestId, clarificationReceipt.runtimeRequestId, receipt.runtimeRequestId" in branch
    replay = source.split("if (!taskContinuationProof)", 1)[1].split("if (approvedSpecialist)", 1)[0]
    assert "expectVerifiedExecutionReceipt(page, id!, taskContinuationProof.answer)" in replay
    assert ".toEqual(taskContinuationProof.receipt)" in replay
    assert "Task reload must not resubmit inference" in replay
    assert ".toHaveLength(3)" in replay
    assert "await requireReviewedRevision(page, target)" in replay


def test_research_continuity_requires_attested_grounded_turns_and_exact_citations() -> None:
    source = SPEC.read_text(encoding="utf-8")
    guard = source.split("if (researchContinuityAcceptance && (", 1)[1].split(")) throw", 1)[0]
    for item in ("!taskContinuityAcceptance", "KAREN_SEARCH_ACCEPTANCE_REQUIRED",
                 "KAREN_SEARCH_ACCEPTANCE_PLATFORM", "KAREN_LOCAL_SEARCH_ACCEPTANCE"):
        assert item in guard
    helper = source.split("async function expectResearchTurnProof(", 1)[1].split("async function readFreshSpecialistEvidence(", 1)[0]
    assert "row.role === \"user\" && row.content === utterance" in helper
    assert "positions.length !== 1" in helper
    assert "event.messageId === assistant.id" in helper
    assert 'metadata.response_source !== "grounded_search_model"' in helper
    assert "validRuntimeRequestId(metadata.runtime_request_id)" in helper
    assert "receipts.length !== 1 || citations.length !== 1" in helper
    assert "karen.verified_citations.v1" in helper
    assert "new Set(urls).size !== urls.length" in helper
    assert 'url.includes("example.invalid")' in helper
    assert ".toEqual(exactProof.urls)" in helper
    # The source disclosure is now an explicit interaction. Keep proof of
    # actual response prose BEFORE opening the message-bound citations, and
    # require the same exact href comparison AFTER the disclosure opens.
    order = [
        "await expectRenderedResearchAnswer(bubble, exactProof.answer)",
        'const region = bubble.getByRole("region", { name: "Previously verified citations", exact: true })',
        'const toggle = region.getByRole("button"',
        "await expect(toggle).toBeVisible",
        'if (await toggle.getAttribute("aria-expanded") === "false") await toggle.click()',
        'await expect(toggle).toHaveAttribute("aria-expanded", "true")',
        'const links = region.getByRole("link")',
        'links.evaluateAll(nodes => nodes.map(node => node.getAttribute("href")))',
        ".toEqual(exactProof.urls)",
    ]
    positions = [helper.index(item) for item in order]
    assert positions == sorted(set(positions))
    rendered = source.split("async function expectRenderedResearchAnswer(", 1)[1].split("async function expectResearchTurnProof(", 1)[0]
    assert "bubble.evaluate" in rendered and "parent.closest(excluded)" in rendered
    assert "karen-copilot-assistant-speaker" in rendered
    assert "karen-copilot-verified-part" in rendered
    assert "window.getComputedStyle(current)" in rendered
    assert "researchProseTokens(answer)" in rendered and "researchProseTokens(prose)" in rendered
    assert '(" " + rendered + " ").includes(" " + expected + " ")' in rendered
    assert "expected.split" in rendered
    branch = source.split("if (researchContinuityAcceptance) {", 1)[1].split("// Synthetic, inert task.", 1)[0]
    assert 'runPersonalTurn(handoff, true)' in branch
    assert 'runPersonalTurn("Write a full research paper.", true)' in branch
    assert "firstReceipt.runtimeRequestId, first.runtimeRequestId, paper.runtimeRequestId" in branch
    assert "firstReceipt.assistantId, first.assistantId, paper.assistantId" in branch
    assert "observedRunRequests.length - initialRunCount).toBe(2)" in branch
    replay = source.split("if (!researchProof)", 1)[1].split("if (approvedSpecialist)", 1)[0]
    assert ".toEqual(first)" in replay and ".toEqual(paper)" in replay
    assert replay.index(".toEqual(paper)") < replay.index("Task reload must not resubmit inference")


def test_kiq_task_and_research_require_approved_local_executor_attribution() -> None:
    source = SPEC.read_text(encoding="utf-8")
    guard = source.split("\nif (taskContinuityAcceptance && (", 1)[1].split(")) throw", 1)[0]
    assert "!validApprovedLocalExecutor(taskExecutor)" in guard
    for key in ("PROVIDER", "MODEL", "ENGINE"):
        assert f"KAREN_TASK_CONTINUITY_{key}" in source
    ordinary = source.split("async function expectVerifiedExecutionReceipt(", 1)[1].split("type ResearchTurnProof", 1)[0]
    assert "taskContinuityAcceptance && (" in ordinary
    assert "matchesApprovedLocalExecutorReceipt(metadata, taskExecutor)" in ordinary
    assert '["provider_runtime", "openai_compatible_engine", "model"].includes(responseSource)' in ordinary
    research = source.split("async function expectResearchTurnProof(", 1)[1].split("async function readFreshSpecialistEvidence(", 1)[0]
    assert "matchesApprovedLocalExecutorReceipt(metadata, taskExecutor)" in research
    assert "expect(replayedReceipt).toEqual(firstReceipt)" in source
    assert "expectVerifiedExecutionReceipt(page, id!, taskContinuationProof.clarification)" in source


def test_standalone_save_browser_proof_is_explicit_and_save_only() -> None:
    source = SPEC.read_text(encoding="utf-8")
    guard = source.split("if (standaloneTaskAcceptance && (", 1)[1].split(")) throw", 1)[0]
    for required in (
        "!localMode", "releaseMode", "authState", "taskContinuityAcceptance",
        "KAREN_STANDALONE_TASK_MUTATION_APPROVED", "KAREN_SANITIZED_ACCOUNT",
        "VERCEL_AUTOMATION_BYPASS_SECRET", "expectedRevision",
        "standaloneOwner.user", "standaloneOwner.tenant",
    ):
        assert required in guard
    scenario = source.split('test("KCON-490C3 local standalone task save survives reload without execution"', 1)[1].split(
        "// KCON-490: real signed-in consumer first turn", 1
    )[0]
    assert "expect(testInfo.retry" in scenario
    assert "Exact approved non-admin principal required" in scenario
    assert scenario.index("await send(prompt)") < scenario.index("await expect(proposalCard).toBeVisible()") < scenario.index("await completedHistory([prompt])")
    assert scenario.index("await reloadChat()") < scenario.index('await send("Confirm")')
    assert scenario.count("await reloadChat()") == 2
    assert 'status: "Pending", runCount: 0, executionId: null, runtimeTaskId: null' in scenario
    assert 'openAutomationWorkspace(page, "My tasks", false)' in scenario
    assert "expect(observedRuns).toHaveLength(2)" in scenario
    assert "page.route(" not in scenario
    assert "route.fulfill(" not in scenario



def test_standalone_local_runner_and_private_report_contract():
    import subprocess
    from scripts.ci.verify_local_browser_report import (
        STANDALONE_TASK_SPEC, STANDALONE_TASK_TITLE, validate_report,
    )
    import pytest

    runner = ROOT / "scripts/ci/kui-local-acceptance.sh"
    subprocess.run(["bash", "-n", str(runner)], check=True)
    source = runner.read_text(encoding="utf-8")
    branch = source.split('if [[ "${RUN_STANDALONE_TASK_LOCAL:-0}" == \'1\' ]]; then', 1)[1].split("# Real browser acceptance", 1)[0]
    for item in ("KAREN_STANDALONE_TASK_MUTATION_APPROVED", "KAREN_SANITIZED_ACCOUNT",
                 "KAREN_CHAT_BOOT_REVISION", "KAREN_E2E_AUTH_STATE", "VERCEL_AUTOMATION_BYPASS_SECRET",
                 "GITHUB_ACTIONS", "KAREN_STANDALONE_TASK_USER_ID", "KAREN_STANDALONE_TASK_TENANT_ID",
                 "--workers=1 --retries=0 --forbid-only", "--standalone-task --list-only",
                 "--standalone-task", "git status --porcelain", "trap 'rm -rf", STANDALONE_TASK_TITLE):
        assert item in branch
    config = (SPEC.parent / "playwright.config.ts").read_text(encoding="utf-8")
    assert "const standaloneTaskAcceptance = process.env.KAREN_STANDALONE_TASK_ACCEPTANCE === '1';" in config
    assert "kexpAcceptance || standaloneTaskAcceptance || firstRunBrowserAcceptance;" in config
    def evidence(title=STANDALONE_TASK_TITLE, file=STANDALONE_TASK_SPEC, **overrides):
        entry = {"projectName": "chromium", "expectedStatus": "passed", "status": "expected",
                 "results": [{"status": "passed", "retry": 0}], **overrides}
        return {"errors": [], "stats": {"expected": 1, "unexpected": 0, "skipped": 0, "flaky": 0},
                "suites": [{"specs": [{"title": title, "file": file, "tests": [entry]}]}]}
    def verify(value, **kwargs):
        validate_report(value, (STANDALONE_TASK_TITLE,), STANDALONE_TASK_SPEC, **kwargs)
    verify(evidence())
    verify(evidence(results=[]), list_only=True)
    for invalid in (evidence(title=STANDALONE_TASK_TITLE + " extra"), evidence(file="other.spec.ts"),
                    evidence(results=[]), evidence(results=[{"status": "passed", "retry": 1}]),
                    evidence(status="skipped"), evidence(projectName="firefox")):
        with pytest.raises(ValueError):
            verify(invalid)
    with pytest.raises(ValueError):
        verify(evidence(), list_only=True)


def test_standalone_browser_discovery_uses_canonical_report_validator():
    workflow = (ROOT / ".github/workflows/main-quality-gate.yml").read_text(encoding="utf-8")
    step = workflow.split("      - name: Discover exact standalone save scenario without authenticating", 1)[1].split("      - name: Build production frontend", 1)[0]
    for item in ("KAREN_STANDALONE_TASK_ACCEPTANCE", "KAREN_STANDALONE_TASK_MUTATION_APPROVED",
                 "kcon490-list@example.invalid", "not-a-real-credential",
                 'export KAREN_CHAT_BOOT_REVISION="$(git rev-parse HEAD)"',
                 "npx playwright test e2e/copilotkit-consumer-boot.spec.ts",
                 "--workers=1 --retries=0 --forbid-only --reporter=json --list",
                 "--standalone-task --list-only", "verify_local_browser_report.py"):
        assert item in step
    assert "secrets." not in step
    assert "playwright install" not in step
    assert "signInApprovedKaren" not in step
