import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const read = (relative: string): string =>
  readFileSync(resolve(process.cwd(), relative), "utf8");

const dashboard = read("src/app/dashboard/page.tsx");
const consumer = read("src/components/chat/copilotkit/KarenCopilotConsumerChat.tsx");
const shell = read("src/components/chat/copilotkit/KarenCopilotChat.tsx");
const controller = read("src/components/chat/copilotkit/KarenCopilotControlledChat.tsx");
const voiceDock = read("src/components/chat/copilotkit/KarenCopilotVoiceDock.tsx");
const history = read("src/components/chat/copilotkit/KarenCopilotHistoryGate.tsx");
const verified = read("src/components/chat/copilotkit/KarenCopilotVerifiedHistory.tsx");
const rail = read("src/components/chat/copilotkit/KarenCopilotVerifiedRail.tsx");
const session = read("src/components/chat/SessionProvider.tsx");
const catalog = read("src/components/chat/KarenComposerRuntimeCatalog.tsx");
const agentDiscovery = read("src/components/chat/KarenComposerAgentDiscovery.tsx");
const pkg = JSON.parse(read("package.json"));
const liveBrowser = read("e2e/copilotkit-consumer-boot.spec.ts");
const approvedBrowser = read("e2e/fixtures/approved-karen-login.ts");
const nativeBrowser = read("e2e/karen-copilotkit-native-acceptance.spec.ts");
const explorerBrowser = read("e2e/file-explorer-real-acceptance.spec.ts");
const nativePreview = read("src/app/acceptance/copilotkit/[conversationId]/page.tsx");
const consumerPreview = read("src/app/acceptance/copilotkit-consumer/[conversationId]/page.tsx");

const draftHook = read("src/components/chat/copilotkit/useKarenPersistedDraft.ts");

describe("canonical CopilotKit chat ownership", () => {
  it("puts consumer language first and defers technical inventory", () => {
    expect(consumer).toContain("What would you like to work on?");
    expect(consumer).toContain("Your space to think, create, and get things done");
    expect(catalog).toContain("Model preferences");
    expect(consumer).not.toContain("Karen runtime controls model execution and saved history");
    expect(catalog).toContain("Automatic lets Karen choose an available model.");
    expect(catalog).not.toContain("Advanced provider details");
    expect(catalog).not.toContain('aria-label="Requested model provider"');
    expect(catalog).toContain('aria-label="Search available models"');
    expect(catalog).toContain('aria-label="Choose a model"');
    expect(catalog).toContain("Configure providers");
    expect(catalog).toContain("model.chat_enabled !== false");
  });


  it("preserves unsent text and keeps destructive draft recovery secondary", () => {
    expect(controller).toContain('aria-label="Draft recovery"');
    expect(controller).toContain('input={{ value: draft, onChange: onDraftChange, onSubmitMessage, onStop, addMenuButton: KarenComposerAddMenu, disclaimer: KarenComposerAccessorySlot, className: "karen-native-composer" }}');
    expect(controller).toContain("<CopilotChatInput.Disclaimer />");
    expect(controller).toContain("accessories: composerAccessories");
    expect(controller).not.toContain('toolsMenu:');
    expect(controller).toContain('{recoveryPanel}');
    expect(controller).not.toContain('karen-unsynced-draft');
    expect(controller).toContain("Copy unsent text");
    expect(controller).toContain("Reconnect and save");
    expect(controller).toContain("<details");
    expect(controller).toContain("Discard local changes and reload saved draft");
    expect(controller).toContain('draftStatus === "conflict" || draftStatus === "unavailable"');
    expect(draftHook).toContain("failureStatus");
    expect(draftHook).toContain("error instanceof ApiError ? error.status : error instanceof TypeError ? -1 : null");
    expect(draftHook).toContain("![-1, 502, 503, 504].includes(failureStatus)");
    expect(draftHook).toContain("reconcileDraftText(base.text, textRef.current, remote.text)");
    expect(draftHook).toContain("revisionRef.current === null");
  });


  it("has exactly one dashboard renderer and no old assistant-ui import", () => {
    expect(dashboard.match(/<KarenCopilotConsumerChat\b/g)).toHaveLength(1);
    expect(dashboard).toContain('onOpenAgents={() => setActiveMainView("agents")}');
    expect(dashboard).toContain("onOpenProviderSettings={() => {");
    expect(dashboard).not.toContain("<KarenAssistantChat");
    expect(dashboard).not.toContain("@/components/chat/assistant-ui/KarenAssistantChat");
    expect(dashboard).toContain("<PrincipalScopedSessionProvider>");
    expect(dashboard).toContain("<SessionProvider storagePrincipal={{");
    expect(dashboard).toContain("tenant_id: user.tenant_id");
    expect(dashboard).toContain("user_id: user.user_id");
    expect(dashboard).toContain('data-testid="persistent-karen-conversation"');
  });

  it("loads CopilotKit CSS from the real shared chat shell, not from previews alone", () => {
    expect(shell).toContain('<link rel="stylesheet" href="/vendor/copilotkit-v2.css" />');
    expect(shell).toContain('enableInspector={false}');
    expect(dashboard).toContain("<KarenCopilotConsumerChat");
    expect(dashboard).toContain('onOpenAgents={() => setActiveMainView("agents")}');
    expect(dashboard).toContain("onOpenProviderSettings={() => {");
    expect(nativePreview).not.toContain('href="/vendor/copilotkit-v2.css"');
    expect(consumerPreview).not.toContain('href="/vendor/copilotkit-v2.css"');
    expect(liveBrowser).toContain("await expectRealCopilotKitStyles(page)");
    expect(liveBrowser).toContain('link.sheet.cssRules.length > 0');
  });

  it("verifies persisted messages through the real browser's bearer and cookie context", () => {
    expect(liveBrowser).toContain("readAuthorizedSameOriginJson(page, draftEndpoint)");
    expect(liveBrowser).toContain("readAuthorizedSameOriginJson(page, endpoint)");
    expect(liveBrowser).toContain('import { readAuthorizedSameOriginJson, signInApprovedKaren } from "./fixtures/approved-karen-login";');
    expect(liveBrowser).not.toContain("async function readAuthorizedSameOriginJson(");
    expect(approvedBrowser).toContain('window.localStorage.getItem("access_token")');
    expect(approvedBrowser).toContain('credentials: "same-origin"');
    expect(approvedBrowser).toContain('redirect: "error"');
    expect(approvedBrowser).toContain('new URL(page.url()).origin !== new URL(configured).origin');
    expect(approvedBrowser).toContain('window.location.origin !== approved || url.origin !== approved');
    expect(approvedBrowser).toContain('!url.pathname.startsWith("/api/")');
    expect(approvedBrowser).toContain('Authorization: `Bearer ${accessToken}`');
    expect(approvedBrowser).toContain('return authorizedSameOriginJson(page, apiPath);');
    expect(nativeBrowser).toContain('const read = (path: string) => readAuthorizedSameOriginJson(page, path);');
    expect(explorerBrowser).toContain('const result = await readAuthorizedSameOriginJson(page, path);');
    expect(liveBrowser).not.toContain("authenticatedRequest.get");
  });

  it("captures only redacted first-send failure provenance in the existing real browser suite", () => {
    expect(liveBrowser).toContain('"kcon490-first-send-failure-receipt"');
    expect(liveBrowser).toContain('schema: "karen.first_send_failure.v1"');
    expect(liveBrowser).toContain('run_http_responses: observedRunResponses.slice(-8)');
    expect(liveBrowser).toContain('run_transport_failures: observedRunTransportFailures.slice(-8)');
    expect(liveBrowser).toContain('draft_cas: draftCas.slice(-8)');
    expect(liveBrowser).toContain('composer_alert_visible: alertVisible');
    expect(liveBrowser).toContain('persisted_assistant_confirmed: false');
    expect(liveBrowser).toContain('correlation_id: /^[A-Za-z0-9_-]{1,128}$/.test(header) ? header : null');
    expect(liveBrowser).toContain('throw error;');
    // No raw request/response bodies, user text, credentials or full URLs in
    // acceptance attachments. They are disabled for public CI.
    expect(liveBrowser).not.toContain('postDataJSON()\n      });');
    expect(liveBrowser).not.toContain('testInfo.attach("chat-transcript"');
    expect(liveBrowser).not.toContain('testInfo.attach("authorization"');
  });

  it("keeps multi-turn personal-context proof in the real governed browser path", () => {
    expect(liveBrowser).toContain(
      'const personalContextAcceptance = process.env.KAREN_PERSONAL_CONTEXT_ACCEPTANCE === "1";',
    );
    expect(liveBrowser).toContain(
      'await test.step(taskContinuityAcceptance ? "KIQ-A01/A02 real delegated task continuity" :',
    );
    expect(liveBrowser).toContain('"KCON-490 real multi-turn personal context", async () => {');
    expect(liveBrowser).toContain('if (personalContextAcceptance || taskContinuityAcceptance) {');
    expect(liveBrowser).toContain('await runPersonalTurn("ANything else?")');
    expect(liveBrowser).toContain(
      '"Yeah like my favorite color, or whatever you can share"',
    );
    expect(liveBrowser).toContain(
      '"I am a vegetarian, and I love dancehall music, it is my favorite genre"',
    );
    expect(liveBrowser).toContain('await expectVerifiedExecutionReceipt(page, id!, expansion)');
    expect(liveBrowser).toContain('await expectVerifiedExecutionReceipt(page, id!, disclosure)');
    expect(liveBrowser).toContain('expect(observedRunRequests.length - initialRunCount).toBe(6)');
    expect(liveBrowser).toContain('const final = await readAuthorizedSameOriginJson(page, endpoint)');
    // Existing first-send authentication, revision and health preflights
    // remain the only authority to run this opt-in multi-turn extension.
    expect(liveBrowser).toContain('if (personalContextAcceptance && !enabled)');
    expect(liveBrowser).toContain('if (personalContextAcceptance && kcon770FaultAcceptance)');
    expect(liveBrowser).toContain('expect(/vegetarian/i.test(disclosure)).toBe(true)');
    expect(liveBrowser).toContain('(elements, expected) => elements.some(');
    expect(liveBrowser).not.toContain('expect(disclosure).toMatch');
    expect(liveBrowser).toContain('trace: "off"');
    expect(liveBrowser).toContain('screenshot: "off"');
    expect(liveBrowser).toContain('video: "off"');
    expect(liveBrowser).not.toContain('testInfo.attach("kcon490-personal-transcript"');
  });

  it("requires authenticated follow-up CAS and SDK failure receipts without private transcript attachments", () => {
    expect(liveBrowser).toContain('let expectedDraftRevision = 2;');
    expect(liveBrowser).toContain('const beforeCas = draftCas.length;');
    expect(liveBrowser).toContain('const beforeRuns = observedRunRequests.length;');
    expect(liveBrowser).toContain('expect(draftCas.slice(beforeCas)).toEqual([');
    expect(liveBrowser).toContain('{ clearing: false, status: 200, revision: expectedDraftRevision + 1 }');
    expect(liveBrowser).toContain('{ clearing: true, status: 200, revision: expectedDraftRevision + 2 }');
    expect(liveBrowser).toContain('observedRunRequests.length - beforeRuns,');
    expect(liveBrowser).toContain('(body as { revision?: unknown }).revision === expectedDraftRevision');
    expect(liveBrowser).toContain('await testInfo.attach("kcon490-followup-failure-receipt", {');
    expect(liveBrowser).toContain('schema: "karen.followup_send_failure.v1"');
    expect(liveBrowser).toContain('draft_cas: draftCas.slice(beforeCas).slice(-8)');
    expect(liveBrowser).toContain('run_http_responses: observedRunResponses.slice(beforeResponses).slice(-8)');
    expect(liveBrowser).toContain('run_transport_failures:');
    expect(liveBrowser).toContain('persisted_assistant_confirmed: persistedAssistantConfirmed');
    const firstLiveFollowup = liveBrowser.indexOf(
      'await test.step(taskContinuityAcceptance ? "KIQ-A01/A02 real delegated task continuity" :',
    );
    const firstReload = liveBrowser.indexOf(
      '    await page.reload();\n    const restored = page.getByTestId("karen-copilot-consumer-chat");',
    );
    expect(firstLiveFollowup).toBeGreaterThan(0);
    expect(firstReload).toBeGreaterThan(firstLiveFollowup);
    expect(liveBrowser).toContain('throw error;');
    // No raw request/response bodies or user-text snapshots in the receipt.
    expect(liveBrowser).not.toContain('testInfo.attach("kcon490-followup-transcript"');
    expect(liveBrowser).not.toContain('submitted_text: utterance');
    expect(liveBrowser).not.toContain('assistant_text: answer');
  });

  it("requires a live non-cacheable backend before approved browser sign-in", () => {
    // Each independent real-browser scenario must verify backend readiness
    // before credentials are used. Do not hardcode the number of scenarios:
    // new time/weather acceptance must increase coverage without weakening auth.
    const postflight = /if \(localSpecialistMode\) \{\s*await requireReviewedRevision\(page, target\);\s*await requireLiveCanonicalBackend\(page, target\);\s*\}/g;
    const isolation = liveBrowser.indexOf("await expectFreshSpecialistIsolation(page, target, id!");
    const postflights = [...liveBrowser.matchAll(postflight)];
    expect(postflights).toHaveLength(1);
    expect(isolation).toBeGreaterThanOrEqual(0);
    expect(postflights[0].index!).toBeGreaterThan(isolation);
    // The local postflight is an extra integrity check, not another login.
    // Every actual owner or foreign-account login still needs its own preflight.
    const documentStart = liveBrowser.indexOf('test("KIQ-03G6 local generated document download and revocation"');
    const documentEnd = liveBrowser.indexOf('test("boots, restores and loads assets without an inspector chunk failure"', documentStart);
    expect(documentStart).toBeGreaterThanOrEqual(0);
    expect(documentEnd).toBeGreaterThan(documentStart);
    const documentTrial = liveBrowser.slice(documentStart, documentEnd);
    const ownerPreflight = documentTrial.indexOf("await requireLiveCanonicalBackend(page, target);");
    const ownerLogin = documentTrial.indexOf("await signInApprovedKaren(page, owner.email!");
    const foreignPreflight = documentTrial.indexOf("await requireLiveCanonicalBackend(active, target);");
    const foreignLogin = documentTrial.indexOf("await signInApprovedKaren(active, account.email!");
    expect(ownerPreflight).toBeGreaterThanOrEqual(0);
    expect(ownerLogin).toBeGreaterThan(ownerPreflight);
    expect(foreignPreflight).toBeGreaterThan(ownerLogin);
    expect(foreignLogin).toBeGreaterThan(foreignPreflight);
    expect(documentTrial.match(/await signInApprovedKaren\(/g)).toHaveLength(2);
    expect(documentTrial.match(/await requireLiveCanonicalBackend\(page, target\);/g)).toHaveLength(2);
    expect(documentTrial.match(/await requireLiveCanonicalBackend\(active, target\);/g)).toHaveLength(1);
    expect(documentTrial.lastIndexOf("await requireLiveCanonicalBackend(page, target);")).toBeGreaterThan(
      documentTrial.indexOf("await archiveCreatedFile()"),
    );
    // The delegated-task postflight follows verified replay, not a new login.
    // Exclude precisely that block's final revision/health pair, after proving
    // its execution order and that there is no extra authentication call.
    const taskStart = liveBrowser.indexOf("if (!taskContinuationProof)");
    const taskEnd = liveBrowser.indexOf("if (approvedSpecialist)", taskStart);
    expect(taskStart).toBeGreaterThanOrEqual(0);
    expect(taskEnd).toBeGreaterThan(taskStart);
    const taskPostflight = liveBrowser.slice(taskStart, taskEnd);
    const taskReplay = taskPostflight.indexOf(".toEqual(taskContinuationProof.receipt)");
    const taskNoResend = taskPostflight.indexOf("Task reload must not resubmit inference");
    const taskRevision = taskPostflight.indexOf("await requireReviewedRevision(page, target);");
    const taskHealth = taskPostflight.indexOf("await requireLiveCanonicalBackend(page, target);");
    expect(taskReplay).toBeGreaterThanOrEqual(0);
    expect(taskNoResend).toBeGreaterThan(taskReplay);
    expect(taskRevision).toBeGreaterThan(taskNoResend);
    expect(taskHealth).toBeGreaterThan(taskRevision);
    expect(taskPostflight.match(/await requireLiveCanonicalBackend\(page, target\);/g)).toHaveLength(1);
    expect(taskPostflight).not.toContain("await signInApprovedKaren(");
    // The standalone save has one login and one independent postflight.
    const standaloneStart = liveBrowser.indexOf('test("KCON-490C3 local standalone task save survives reload without execution"');
    const standaloneEnd = liveBrowser.indexOf("// KCON-490: real signed-in consumer first turn", standaloneStart);
    expect(standaloneStart).toBeGreaterThan(documentEnd);
    expect(standaloneEnd).toBeGreaterThan(standaloneStart);
    const standalone = liveBrowser.slice(standaloneStart, standaloneEnd);
    const standaloneHealth = "await requireLiveCanonicalBackend(page, target);";
    const standaloneRevision = "await requireReviewedRevision(page, target);";
    const standaloneLogin = "await signInApprovedKaren(";
    expect(standalone.match(/await signInApprovedKaren\(/g)).toHaveLength(1);
    expect(standalone.match(/await requireLiveCanonicalBackend\(page, target\);/g)).toHaveLength(2);
    expect(standalone.match(/await requireReviewedRevision\(page, target\);/g)).toHaveLength(2);
    expect(standalone.indexOf(standaloneRevision)).toBeLessThan(standalone.indexOf(standaloneHealth));
    expect(standalone.indexOf(standaloneHealth)).toBeLessThan(standalone.indexOf(standaloneLogin));
    expect(standalone.lastIndexOf(standaloneRevision)).toBeGreaterThan(standalone.lastIndexOf("await verifyDefinition();"));
    expect(standalone.lastIndexOf(standaloneHealth)).toBeGreaterThan(standalone.lastIndexOf(standaloneRevision));
    const standalonePostflight = standalone.lastIndexOf(standaloneHealth);
    const beforeCredentials = (liveBrowser.slice(0, documentStart) + liveBrowser.slice(documentEnd))
      .replace(postflight, "")
      .replace(taskPostflight, taskPostflight.replace("await requireLiveCanonicalBackend(page, target);", ""))
      .replace(standalone, standalone.slice(0, standalonePostflight) + standalone.slice(standalonePostflight + standaloneHealth.length));
    const preflights = [...beforeCredentials.matchAll(/await requireLiveCanonicalBackend\(page, target\);/g)]
      .map(match => match.index!);
    const signIns = [...beforeCredentials.matchAll(/await signInApprovedKaren\(page, (?:approvedEmail!, approvedPassword!|account\.email!, account\.password!), \{ allowLocalLoopback: localMode \}\);/g)]
      .map(match => match.index!);
    expect(preflights.length).toBeGreaterThanOrEqual(3);
    expect(signIns).toHaveLength([...beforeCredentials.matchAll(/await signInApprovedKaren\(/g)].length);
    expect(preflights).toHaveLength(signIns.length);
    preflights.forEach((position, index) => {
      expect(position).toBeLessThan(signIns[index]);
      if (index > 0) {
        expect(position).toBeGreaterThan(signIns[index - 1]);
      }
    });
    expect(liveBrowser).toContain("backend_ready: true");
    expect(liveBrowser).toContain('new URL("/api/health", target)');
    expect(liveBrowser).toContain("maxRedirects: 0");
    expect(liveBrowser).toContain('response.headers()["cache-control"] ?? ""');
    expect(liveBrowser).toContain('const firstReceipt = await expectVerifiedExecutionReceipt(page, id!, persistedAnswer, approvedSpecialist);');
    expect(liveBrowser).toContain('const replayedReceipt = await expectVerifiedExecutionReceipt(page, id!, persistedAnswer, approvedSpecialist);');
  });

  it("uses the governed runtime, canonical session and verified history", () => {
    expect(consumer).toContain("useSession()");
    expect(consumer).toContain("<KarenCopilotChat");
    expect(consumer).toContain("workspaceRunId={workspaceRunId}");
    expect(shell).toContain('runtimeUrl="/api/copilotkit"');
    expect(shell).toContain("<KarenCopilotHistoryGate conversationId={conversationId}");
    expect(shell).toContain("onStartNewConversation={onStartNewConversation}");
    expect(shell).toContain("<KarenCopilotVerifiedRail />");
    expect(history).toContain("parseKarenVerifiedHistory(");
    expect(history).toContain("agent.setMessages(messages)");
    expect(history).toContain("snapshot.threadId !== conversationId");
    expect(session).toContain("workspaceRunId: string | null");
  });

  it("externalizes only the Node-side CopilotKit runtime dynamic loader", () => {
    const nextConfig = read("next.config.ts");
    const route = read("src/app/api/copilotkit/[[...slug]]/route.ts");
    const packageInfo = JSON.parse(read("package.json"));

    // The 1.79.1 server SDK imports channel-manager.mjs, whose dynamic
    // require is not statically resolvable by the Webpack app-route bundle.
    // Next 15's public API keeps only this server package on native Node
    // resolution; the browser SDK and app router remain bundle-owned.
    expect(packageInfo.dependencies["@copilotkit/runtime"]).toBe("1.79.1");
    expect(nextConfig).toContain("serverExternalPackages: ['@copilotkit/runtime']");
    expect(nextConfig).not.toContain("serverExternalPackages: ['@copilotkit/react-core']");
    expect(nextConfig).not.toContain("ignoreWarnings");
    expect(route).toContain('export const runtime = "nodejs";');
    expect(route).toContain('await import("@copilotkit/runtime/v2")');
    expect(route.indexOf("COPILOTKIT_TELEMETRY_DISABLED")).toBeLessThan(
      route.indexOf('await import("@copilotkit/runtime/v2")'),
    );
  });

  it("registers a scoped SDK agent from one canonical owner only", () => {
    expect(history).toContain("const registration = useAgent({");
    expect(history).toContain("ScopedAgentContext.Provider value={{ ...registration, refreshVerifiedHistory, recoveryRun, revisionBoundSubmission, attachmentDraftSubmission }}");
    expect(history.match(/\buseAgent\(/g)).toHaveLength(1);
    expect(history).toContain("restoreHistoryRef.current = restore;");
    expect(history).toContain("export function useKarenScopedAgent()");
    expect(controller).toContain("const { agent, isReady, refreshVerifiedHistory, recoveryRun, revisionBoundSubmission, attachmentDraftSubmission } = useKarenScopedAgent()");
    expect(controller).toContain("await refreshVerifiedHistory()");
    expect(controller).not.toContain("useAgent(");
    expect(controller).not.toContain("registerProxiedAgent");
  });

  it("requires explicit submission, backend stop receipts and revision-bound governed handoff", () => {
    expect(controller).toContain("prepareSubmission(text)");
    expect(controller).toContain("await prepareRevisionSubmission(text)");
    expect(controller).toContain("await refreshSubmittedDraft()");
    expect(draftHook).toContain('return "draft-v1-" + revision;');
    expect(draftHook).toContain("return clearBeforeSubmit(submittedText)");
    expect(draftHook).toContain("await startSave()");
    expect(controller).toContain("copilotkit.runAgent(Object.keys(forwardedProps).length ? { agent, forwardedProps } : { agent })");
    expect(controller.match(/\bcopilotkit\.runAgent\(/g)).toHaveLength(1);
    expect(controller).toContain("await prepareAttachmentSubmission(text, attachments)");
    expect(controller).toContain("...(attachedSubmission ? { attachment_references: attachedSubmission.attachmentReferences } : {})");
    expect(controller).toContain("sameModelConnection(original, modelConnection)");
    expect(controller).toContain("parseConnectionObservation(connectionEvidence, submissionId)");
    expect(controller).toContain("attachmentAdmissionScope.current !== attachmentScope");
    expect(controller).toContain("validStopReceipt(receipt)");
    expect(controller).toContain("copilotkit.stopAgent({ agent })");
    expect(controller).toContain("KarenCopilotVoiceDock");
    expect(controller).toContain('disabled={draftStatus !== "ready" || agent.isRunning || failedSubmission !== null}');
    expect(voiceDock).toContain("KarenLocalDictationCapture");
    expect(voiceDock).toContain("KarenBrowserDictationCapture");
    expect(voiceDock).toContain("apiClient.getVoiceEngineCatalog()");
    expect(voiceDock).toContain("apiClient.getVoiceSelection()");
    expect(voiceDock).toContain("apiClient.setVoiceSelection(");
    expect(voiceDock).toContain("useAssistantPlaybackPhase()");
    expect(voiceDock).toContain("onClick={stopAssistantPlayback}");
    expect(voiceDock).toContain('aria-label="Stop Karen speech playback"');
    expect(voiceDock).not.toContain("synthesizeLocalVoice(");
    expect(voiceDock).not.toContain("runAgent(");
    expect(voiceDock).not.toContain("transcribeLocalAudio(");
    expect(controller).not.toContain("@assistant-ui/");
  });

  it("renders verified receipts and no invented historical agent activity", () => {
    expect(verified).toContain("parseKarenVerifiedHistory");
    expect(verified).toContain("KarenRestoredExecutionReceipt");
    expect(rail).toContain("useKarenVerifiedResponseContext()");
    expect(rail).toContain("selected.agentSteps");
    expect(rail).not.toContain("agentSteps={[]}");
    expect(rail).toContain("No attested agent steps are available for the selected saved assistant turn.");
    expect(rail).not.toContain("projectObservedAgentSteps");
  });

  it("uses the existing plugin workspace for discovery without adding a composer execution route", () => {
    expect(dashboard).toContain("onOpenPlugins={() => {");
    expect(dashboard).toContain('setActiveMainView("pluginOverview")');
    expect(consumer).toContain("onOpenPlugins={strictInitialSession ? undefined : onOpenPlugins}");
    expect(shell).toContain("onOpenPlugins={onOpenPlugins}");
    expect(controller).toContain("navigateCapabilityWorkspace(onOpenPlugins, dismiss)");
    expect(controller).toContain("Explore plugins &amp; tools");
    expect(controller).not.toContain('"/api/extensions/list"');
    expect(consumer).toContain("allowCapabilityInspection={!strictInitialSession}");
    expect(shell).toContain("allowCapabilityInspection={allowCapabilityInspection}");
    expect(controller).toContain("prepareEmptyDraft(CAPABILITY_INSPECTION_PROMPT)");
    expect(controller).toContain('const CAPABILITY_INSPECTION_PROMPT = "What tools do you currently have available?";');
  });

  it("retains canonical agent workspace handoff and model discovery", () => {
    expect(dashboard).toContain("function AgentWorkspaceView");
    expect(dashboard).toContain("setWorkspaceRunId(runId); openChat()");
    expect(catalog).not.toContain('"/api/agent-runtime/catalog"');
    expect(agentDiscovery).toContain('"/api/agent-runtime/catalog"');
    expect(agentDiscovery).toContain("Discovery only.");
    expect(agentDiscovery).not.toContain("executeAgent(");
    expect(controller).toContain("<KarenComposerAgentDiscovery");
  });

  it("rejects assistant-ui packages after renderer retirement", () => {
    expect(pkg.dependencies["@copilotkit/react-core"]).toBe("1.79.1");
    expect(pkg.dependencies["@assistant-ui/react"]).toBeUndefined();
    expect(pkg.dependencies["@assistant-ui/react-ag-ui"]).toBeUndefined();
    expect(pkg.dependencies["@ag-ui/client"]).toBe("1.0.2");
  });
});
