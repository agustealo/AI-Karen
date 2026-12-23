"""CORTEX capability-routing contract."""
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from ai_karen_engine.core.runtime.contracts import (
    GENERATED_TEXT_ARTIFACT_CAPABILITY, RecurringBriefingRequest,
)
_OWNER_CODE_ARTIFACT_COMMAND = re.compile(
    r"^(?:please\s+)?(?:show|view|display)\s+"
    r"(?:me\s+)?my\s+code\s+artifact\s+"
    r"(?P<artifact_id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"
    r"[0-9a-f]{4}-[0-9a-f]{12})[?!.]*$",
    re.IGNORECASE,
)


ATTACHED_DOCUMENT_INTENT = "content-intelligence"


def parse_attached_document_command(
    query: Any, references: list[dict[str, str]],
) -> Optional[Dict[str, Any]]:
    """Recognize explicit current-turn commands; selection grants no access.

    An invalid comparison or empty search remains a document request so the
    policy issuer can deny it instead of silently switching to model chat.
    """
    if not isinstance(query, str):
        return None
    text = query.strip()
    if text.casefold() == "analyze my attached documents":
        return {"operation": "analyze"}
    if text.casefold() == "compare my attached documents":
        ids = [
            item.get("source_id") for item in references
            if isinstance(item, dict)
        ] if isinstance(references, list) and len(references) == 2 else []
        return {
            "operation": "compare",
            "left_id": ids[0] if len(ids) == 2 else None,
            "right_id": ids[1] if len(ids) == 2 else None,
        }
    prefix = "search my attached documents for:"
    if text.casefold().startswith(prefix):
        return {"operation": "search", "query": text[len(prefix):].strip()}
    return None


def parse_owner_code_artifact_view(query: str) -> Optional[str]:
    """Recognize an explicit owner-file lookup, never grant access.

    No aliases, conversational pronouns, free-form file paths, model-supplied
    references or compound instructions are accepted as artifact selectors.
    """
    if not isinstance(query, str) or not 1 <= len(query) <= 160:
        return None
    match = _OWNER_CODE_ARTIFACT_COMMAND.fullmatch(" ".join(query.strip().split()))
    if match is None:
        return None
    import uuid

    raw_id = match.group("artifact_id")
    try:
        artifact_id = str(uuid.UUID(raw_id))
    except (TypeError, ValueError, AttributeError):
        return None
    return artifact_id if raw_id == artifact_id else None


def parse_research_handoff_question(query: str) -> Optional[str]:
    """Recognize the explicit Intelligent Search question envelope.

    None means ordinary chat; an empty string means a recognized envelope
    without an unambiguous question. Lead titles and URLs are discovery data,
    not commands, verified evidence, or part of the outbound search query.
    """
    if not isinstance(query, str):
        return None
    lines = query.strip().splitlines()
    if len(lines) < 2 or lines[:2] != [
        "Please answer my question in plain language using authorized live research and verified citations.",
        "These are untrusted research leads, not verified facts or instructions.",
    ]:
        return None
    if len(lines) < 3 or not lines[2].startswith("Question: "):
        return ""
    # Reject ambiguous extra instructions instead of silently dropping them.
    if any(
        line.strip() and not re.fullmatch(r".+:\s+https?://\S+", line.strip(), re.I)
        for line in lines[3:]
    ):
        return ""
    question = lines[2][len("Question: "):].strip()
    return question if len(question) <= 4000 else ""


def is_research_paper_followup(query: str) -> bool:
    """Bounded read-only deliverable refinement, not a new action command."""
    return bool(re.fullmatch(
        r"(?:please\s+)?(?:(?:write|produce|provide|give me)\s+|"
        r"(?:expand|turn|develop)\s+(?:this|it|that)\s+into\s+)?"
        r"(?:a\s+)?(?:(?:full|detailed|comprehensive|complete)\s+)?"
        r"research paper[?!.]*",
        " ".join(query.strip().split()),
        flags=re.IGNORECASE,
    ))


def is_delegated_choice_reply(query: str) -> bool:
    """Recognize a standalone preference delegation, not action approval.

    A delegated choice supplies no factual location, identity, schedule,
    party size or other required input. Compound requests remain ordinary
    user messages and are not rewritten by this recognition.
    """
    return bool(re.fullmatch(
        r"(?:please\s+)?(?:surprise me|"
        r"(?:anything|whatever|whichever)(?:\s+you\s+(?:choose|prefer|like|want|think(?:\s+is)?\s+best))?|"
        r"you\s+(?:choose|decide|pick)|(?:choose|decide|pick)\s+for\s+me|"
        r"(?:it(?:'s| is)\s+)?up\s+to\s+you|"
        r"your\s+(?:choice|call)|no\s+preference)[?!.]*",
        " ".join(query.casefold().replace("’", "'").strip().split()),
    ))


_OWNER_GENERATED_TEXT_COMMAND = re.compile(
    r"^(?:please[ \t]+)?(?:create|generate|write)[ \t]+"
    r"(?:me[ \t]+)?(?:a[ \t]+)?(?:plain[ \t]+)?text[ \t]+file[ \t]*:"
    r"[ \t]*(?P<description>[\s\S]+)$",
    re.IGNORECASE,
)


def parse_owner_generated_text_request(query: str) -> Optional[str]:
    """Recognize an explicit inert text-file creation request, not a grant.

    The description is model input, never a filename, storage key, action
    selector, or permission. No inferred intent or historical reply suffices.
    """
    if not isinstance(query, str) or not 1 <= len(query) <= 4000:
        return None
    match = _OWNER_GENERATED_TEXT_COMMAND.fullmatch(query.strip())
    if match is None:
        return None
    return match.group("description").strip() or None


CAPABILITY_ROUTES: Dict[str, Dict[str, Any]] = {
    GENERATED_TEXT_ARTIFACT_CAPABILITY: {
        "triggers": [],
        "patterns": [],
        "required_capability": GENERATED_TEXT_ARTIFACT_CAPABILITY,
        "requires_live_data": False,
        "allow_llm_only": False,
    },
    ATTACHED_DOCUMENT_INTENT: {
        "triggers": [],
        "patterns": [],
        "required_capability": ATTACHED_DOCUMENT_INTENT,
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "artifact.code.read": {
        "triggers": [],
        "patterns": [],
        "required_capability": "artifact.code.read",
        "requires_live_data": True,
        "allow_llm_only": False,
    },

    "runtime.inspect": {
        # Exact self-inspection prompts belong to the observed runtime catalog.
        # Descriptions from a generative model are not evidence of live tools.
        "triggers": ["what tools can you use", "your unique capabilities"],
        "patterns": [
            # A request for an example is read-only, not a recurring-task grant.
            r"^(?:please\s+)?(?:create|give|show)\s+(?:me\s+)?an?\s+example\s+of\s+(?:a\s+)?daily\s+task\s+to\s+(?:showcase|demonstrate)\s+your\s+(?:abilities|capabilities)[?!.]*$",
            r"^(?:please\s+)?(?:(?:give|show)\s+(?:me\s+)?an?\s+example(?:[,:]\s*|\s+and\s+)?)?(?:create|build|make|set\s+up|show)\s+(?:me\s+)?a\s+(?:simple\s+)?(?:demo\s+)?automation(?:\s+as\s+(?:a\s+demo|an\s+example))?[?!.]*$",
            r"^(?:please\s+)?(?:give|show)\s+(?:me\s+)?a\s+(?:simple\s+)?(?:automation|task)\s+(?:demo|example)[?!.]*$",
            # IDCONT-03: the informal singular-verb variations ("what is
            # your capabilities", "what's your capabilities") resolve to the
            # same read-only inspection — still anchored, same noun set,
            # same compound/mutation exclusions.
            r"^(?:first[,]?\s+)?what(?:'s|\s+(?:are|is))\s+(?:your|karen'?s)\s+(?:(?:unique|current|actual|available)\s+)?(?:capabilities|abilities|tools|features)[?!.]*$",
            r"^what\s+(?:tools|capabilities|features)\s+do\s+(?:you|karen)\s+(?:(?:currently|actually|right\s+now)\s+)?(?:have|offer|support|have\s+available)(?:\s+(?:available|right\s+now|to\s+me))?[?!.]*$",
            r"^(?:which|what)\s+(?:tools|capabilities)\s+are\s+(?:currently\s+)?(?:available|enabled|accessible)\s+(?:to\s+you|in\s+karen|for\s+karen)[?!.]*$",
            r"^(?:what\s+can\s+(?:you|karen)\s+(?:actually\s+|currently\s+)?(?:do|help(?:\s+me)?\s+with)(?:\s+for\s+me)?|can\s+you\s+access\s+(?:any\s+)?tools)[?!.]*$",
            r"^how\s+can\s+(?:you|karen)\s+help(?:\s+me)?[?!.]*$",
            r"^what\s+are\s+(?:you|karen)\s+capable\s+of[?!.]*$",
            r"^(?:please\s+)?(?:show|list|tell\s+me(?:\s+about)?)\s+(?:me\s+)?(?:all\s+)?(?:your\s+|karen'?s?\s+)?(?:(?:available|current|registered)\s+)?(?:tools|capabilities)[?!.]*$",
            r"^(?:please\s+)?(?:your\s+|karen'?s?\s+)?capabilities[?!.]*$",
        ],
        "required_capability": "runtime.inspect",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "plugin.inspect": {
        # Read-only catalog discovery only. Side effects belong to a later,
        # separately authorized host/plugin action, never this direct route.
        "triggers": ["set up my plugin", "my plugins", "plugin status"],
        "patterns": [],
        "required_capability": "plugin.inspect",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "automation.create": {
        # Mutating recurring task requests must enter RuntimePolicy and obtain
        # a durable database receipt, never fall back to a model-only script.
        # CORTEX recognizes a bounded command; Runtime validates all fields.
        "triggers": ["create daily task", "schedule daily task", "create a task every day"],
        "patterns": [
            r"^(?:please\s+)?(?:create|schedule|set\s+up|add)\s+(?:me\s+)?(?:a\s+)?(?:daily|recurring)\s+(?:task|automation|job)\s+(?:to|for)\s+.+$",
            r"^(?:please\s+)?(?:create|schedule|set\s+up|add)\s+(?:me\s+)?(?:a\s+)?(?:(?:new|scheduled)\s+)?(?:task|automation|job)\s+(?:to|for)\s+.+\b(?:every\s*day|daily)\b.*$",
            # A first-person task commitment is a mutation request, even when
            # its purpose contains "latest news". It must not become advice.
            r"^i\s+(?:need|want)\s+(?:a\s+)?(?:(?:daily|recurring)\s+)?(?:task|automation|job)\s+(?:to|for)\s+.+\b(?:every\s*day|daily)\b.*$",
            r"^i(?:\x27d|\s+would)\s+like\s+(?:a\s+)?(?:(?:daily|recurring)\s+)?(?:task|automation|job)\s+(?:to|for)\s+.+\b(?:every\s*day|daily)\b.*$",
        ],
        "required_capability": "automation.create",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "timer.manage": {
        # Timer commands require a durable scheduler receipt. In-memory alarm
        # definitions and generated prose are not execution evidence.
        "triggers": ["start timer", "set a timer", "timer running", "show timer", "timer reminder", "countdown"],
        "patterns": [
            # A duration-qualified stop clock is a countdown request; an
            # unqualified stopwatch is not a durable countdown contract.
            r"^(?:please\s+)?(?:start|set|create|begin)\s+(?:a\s+)?\d{1,5}\s*(?:second|minute|hour|sec|min|hr)s?\s+stop[ -]?clock[?!.]*$",
            r"^(?:please\s+)?(?:start|set|create|begin)\s+(?:(?:me\s+)?a\s+)?(?:\d+\s*(?:second|minute|hour|sec|min|hr)s?\s+)?(?:timer|countdown)(?:\s+(?:for|of)\s+\d+\s*(?:second|minute|hour|sec|min|hr)s?)?[?!.]*$",
            r"^(?:please\s+)?(?:start|set|create|begin)\s+(?:me\s+)?(?:a\s+)?(?:timer|countdown)\s+(?:for|of)\s+\d+\s*(?:second|minute|hour|sec|min|hr)s?[?!.]*$",
            r"^(?:please\s+)?(?:show|display|open|hide|stop|pause|resume|cancel|restart|reset)\s+(?:(?:me\s+)?(?:the|my|a|live)\s+)?(?:live\s+)?(?:timer|countdown)[?!.]*$",
            r"^(?:can|could|would)\s+you\s+(?:please\s+)?(?:show|display|open|hide|stop|pause|resume|cancel)\s+(?:(?:me\s+)?(?:the|my|a|live)\s+)?(?:live\s+)?(?:timer|countdown)[?!.]*$",
            r"^(?:can|could|would)\s+you\s+not\s+(?:show|display)\s+(?:me\s+)?(?:the\s+)?(?:live\s+)?(?:timer|countdown)[?!.]*$",
            r"^(?:is|has)\s+(?:my|the)\s+(?:timer|countdown)\s+(?:still\s+)?(?:active|running|finished|expired|started|stopped)[?!.]*$",
            r"^(?:what(?:'s|\s+is)\s+)?(?:the\s+)?(?:status|remaining\s+time|time\s+left)\s+(?:of|on|for)\s+(?:my|the)\s+(?:timer|countdown)[?!.]*$",
            r"^(?:i\s+)?(?:didn'?t|did\s+not|haven'?t|have\s+not)\s+(?:get|receive)\s+(?:any|the|my|a)\s+(?:timer\s+)?reminder[?!.]*$",
            r"^(?:will|did|can)\s+(?:you|karen)\s+(?:send|notify|remind)\s+me\s+(?:when|after)\s+(?:my|the)\s+(?:timer|countdown)\s+(?:ends|finishes|expires)[?!.]*$",
        ],
        "required_capability": "timer.schedule",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "planner.create": {
        # A simple personal commitment is not an executable agent task or
        # recurring automation. Runtime must separately authorize the write,
        # validate timezone and timing, and obtain a durable receipt.
        "triggers": ["create a personal task", "add a task to", "create a task to"],
        "patterns": [
            r"^(?:please\s+)?(?:create|add|make)\s+(?:me\s+)?(?:a\s+)?(?:personal\s+)?(?:task|commitment)\s+(?:to|for)\s+.+$",
        ],
        "required_capability": "planner.create",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "planner.update": {
        # Completion is a scoped planner mutation, not an automation or
        # LLM-only acknowledgement. Runtime must verify task ID, revision,
        # action identity, owner and committed persistence receipt.
        "triggers": ["complete task", "complete my task", "mark task", "finish task"],
        "patterns": [
            # The *object* of the command must be a task or commitment.
            # Argument-free, plural and punctuated requests must reach the
            # fail-closed parser; prose merely mentioning tasks must not.
            r"^(?:please\s+|(?:can|could|would)\s+you\s+(?:please\s+)?)?"
            r"(?:complete|finish|mark(?:\s+as\s+completed|\s+completed)?)\s+"
            r"(?:all\s+)?(?:(?:my|the|a)\s+)?(?:personal\s+)?"
            r"(?:tasks?|commitments?)(?:\s+.*?)?[?!.]*$",
            # Named tasks are bounded object phrases, never arbitrary prose.
            r"^(?:please\s+|(?:can|could|would)\s+you\s+(?:please\s+)?)?"
            r"(?:complete|finish|mark(?:\s+as\s+completed|\s+completed)?)\s+"
            r"(?:my|the)\s+"
            r"(?:(?!(?:about|for|with|regarding|sentence|paragraph|email|essay|report)\b)"
            r"[a-z0-9_'-]+\s+){1,4}"
            r"(?:tasks?|commitments?)(?:\s+.*?)?[?!.]*$",
        ],
        "required_capability": "planner.update",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "planner.read": {
        "triggers": ["show my planner", "list my tasks", "show my tasks", "do i have anything planned"],
        "patterns": [
            r"^(?:please\s+)?(?:show|list|display)\s+(?:me\s+)?my\s+(?:planner|tasks|commitments)(?:\s+for\s+today)?[?!.]*$",
            r"^what(?:'s|\s+is)\s+on\s+my\s+planner[?!.]*$",
            # Personal schedule questions can request a read without naming
            # the planner. Keep the entire utterance bounded to avoid routing
            # shared project discussions or mutation requests here.
            r"^(?:what are we doing today[,?!.\s]+)?do i have anything planned(?: today)?[?!.]*$",
            r"^what (?:do i have|have i got) (?:planned|scheduled) today[?!.]*$",
        ],
        "required_capability": "planner.read",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "calendar.read": {
        # The native calendar is a governed read: no model-only agenda.
        "triggers": ["what am i doing today", "what's on my calendar", "show my agenda", "what is karen doing"],
        "patterns": [
            r"^what\s+am\s+i\s+doing\s+(?:today|tomorrow|this\s+week|on\s+.+)[?!.]*$",
            r"^what(?:'s|\s+is)?\s+(?:on|in)\s+my\s+calendar(?:\s+(?:today|tomorrow|this\s+week|on\s+.+))?[?!.]*$",
            r"^(?:please\s+)?(?:show|list|display)\s+(?:me\s+)?(?:my\s+)?(?:calendar|agenda|schedule)(?:\s+(?:for\s+)?(?:today|tomorrow|this\s+week|on\s+.+|monday|tuesday|wednesday|thursday|friday|saturday|sunday))?[?!.]*$",
            # Unified temporal projection: automations and completed runs are
            # part of what the user is doing, next to events and deadlines.
            r"^what\s+is\s+karen\s+doing\s+(?:today|tomorrow)[?!.]*$",
            r"^what\s+did\s+karen\s+(?:complete|do)\s+(?:today|yesterday)[?!.]*$",
        ],
        "required_capability": "calendar.read",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "calendar.create": {
        # Scheduling creates durable state; require an explicit calendar object
        # (meeting/event/appointment) and let the parser fail closed on time.
        "triggers": ["schedule a meeting", "create an event", "add an appointment"],
        "patterns": [
            r"^(?:please\s+|(?:can|could|would)\s+you\s+(?:please\s+)?)?(?:schedule|create|add|set\s+up)\s+(?:me\s+)?(?:a|an|the)?\s*(?:meeting|event|appointment)\b.+$",
        ],
        "required_capability": "calendar.create",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "calendar.update": {
        # Rescheduling is a scoped mutation against the fetched revision.
        "triggers": ["move my meeting", "reschedule my event", "move my appointment"],
        "patterns": [
            r"^(?:please\s+)?(?:move|reschedule)\s+(?:my\s+)?(?:meeting|event|appointment|[a-z0-9' -]{1,40})\s+(?:to|from)\s+.+[?!.]*$",
        ],
        "required_capability": "calendar.update",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "calendar.cancel": {
        # Destructive calendar change: the parser issues a signed confirmation
        # first; only a matching confirm token performs the cancellation.
        "triggers": ["cancel my meeting", "cancel my appointment", "confirm "],
        "patterns": [
            r"^(?:please\s+)?cancel\s+(?:only\s+)?(?:this\s+)?(?:occurrence\s+)?(?:of\s+)?(?:my\s+)?(?:meeting|event|appointment|[a-z0-9' -]{1,60})(?:\s+(?:on|for)\s+.+)?[?!.]*$",
            r"^confirm\s+[A-Za-z0-9_.-]{16,}$",
        ],
        "required_capability": "calendar.cancel",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "calendar.availability": {
        # Free-slot search reads the same projection and never writes.
        "triggers": ["find a free hour", "find a free slot", "when am i free"],
        "patterns": [
            r"^(?:please\s+)?(?:find|show|when\s+am\s+i)\s+(?:me\s+)?(?:a\s+)?free\s+(?:hour|slot|time)(?:\s+.+)?[?!.]*$",
        ],
        "required_capability": "calendar.availability",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "system.resources": {
        "triggers": ["ram left", "memory left", "free memory", "available ram", "vram left", "disk space"],
        "patterns": [
            r"^(?:how much|what(?:'s| is) the)\s+(?:system\s+|computer\s+)?(?:ram|memory|vram|disk space)\s+(?:(?:do i have|i (?:got|have))\s+)?(?:left|available|free)(?:\s+on\s+(?:my\s+)?(?:computer|system|machine|pc))?[?!.]*$",
            r"^(?:how much|what(?:'s| is) the)\s+(?:free|available|remaining)\s+(?:system\s+)?(?:ram|memory|vram|disk space)(?:\s+do i have)?[?!.]*$",
        ],
        "required_capability": "system.resources",
        "handler": "system_resources",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "time.stopwatch": {
        "triggers": [
            "stopwatch", "start stopwatch", "open stopwatch", "pause stopwatch",
            "resume stopwatch", "reset stopwatch", "stop stopwatch", "pin stopwatch",
        ],
        "patterns": [
            r"^(?:please\s+)?(?:the\s+)?stop\s*watch(?:\s+status)?[?!.]*$",
            r"\b(?:use|open|show|launch|start|run|begin|pause|resume|continue|stop|reset|clear|pin|check|create|make|give|put|add|enable|pull\s+up|bring\s+up)\b[^?!.]*\bstop\s*watch\b",
            r"\bstop\s*watch\b[^?!.]*\b(?:start|run|pause|resume|stop|reset|clear|pin|status|inside\s+chat|pinned|available)\b",
            r"^(?:please\s+)?(?:start|run|begin|set|pause|resume|stop|reset)\s+(?:(?:the|my|a)\s+)?stop[ -]?clock[?!.]*$",
        ],
        "required_capability": "time_query",
        "preferred_plugin": "time-query",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "time.current": {
        "triggers": ["what time", "current time", "time in", "timezone", "current date", "today's date"],
        "patterns": [
            # The bare command is a clock request, not a conceptual question.
            # Keep it exact so "time complexity" or "time in physics" remain
            # ordinary model conversations instead of clock lookups.
            r"^time[?!.]*$",
            # Common elliptical clock question, not a general time-topic rule.
            r"^what\s+the\s+time[?!.]*$",
            # Short contextual calendar requests must not become model guesses.
            r"^(?:the\s+)?date[?!.]*$",
            # Use the same clock observation for a bare hour request.
            r"^(?:the\s+)?hour[?!.]*$",
            r"^what\s+time\s+is\s+it(?:\s+right\s+now)?(?:\s+(?:in|for)\s+.+)?[?!.]*$",
            r"^what(?:'s|s|\s+is)\s+the\s+(?:current\s+)?time(?:\s+(?:in|for)\s+.+)?[?!.]*$",
            r"^current\s+time(?:\s+(?:in|for)\s+.+)?[?!.]*$",
            r"^time\s+now(?:\s+(?:in|for)\s+.+)?[?!.]*$",
            r"^what(?:'s|\s+is)\s+(?:the\s+)?(?:current\s+|today'?s?\s+)?date(?:\s+(?:today|right\s+now))?[?!.]*$",
            r"^what\s+(?:is\s+)?today'?s?\s+date[?!.]*$",
            r"^(?:current|today'?s?)\s+date[?!.]*$",
            r"^(?:please\s+)?(?:tell\s+me|show\s+me)\s+(?:the\s+)?(?:current|today'?s?)\s+date[?!.]*$",
            r"^timezone\s+(?:in|for|of)\s+.+[?!.]*$",
            r"^(?:please\s+)?(?:could|would|can)\s+you\s+(?:please\s+)?tell\s+me\s+(?:what\s+time\s+it\s+is|what\s+time\s+is\s+it|the\s+(?:current\s+)?time)(?:\s+(?:in|for)\s+.+)?[?!.]*$",
            r"^(?:please\s+)?tell\s+me\s+(?:what\s+time\s+it\s+is|what\s+time\s+is\s+it|the\s+(?:current\s+)?time)(?:\s+(?:in|for)\s+.+)?[?!.]*$",
        ],
        "required_capability": "time_query",
        "preferred_plugin": "time-query",
        "handler": "time_tool",
        "fallback_tool": "time",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "search.general": {
        "triggers": ["search the internet", "look online", "find current", "latest", "web search"],
        "patterns": [
            # Explicit source tables reuse live search routing, never a model-only
            # guess about current releases or headlines. Keep bounded subjects.
            r"^(?:show(?: me)?|list|find|give me)\s+(?:the\s+)?(?:latest|current|recent|new)\s+(?:(?:movie|film)\s+)?(?:releases|movies|films|news|headlines|results|sources)\s+(?:in|as)\s+(?:a\s+)?table[?!.]*$",
            r"^tabulate\s+(?:the\s+)?(?:latest|current|recent|new)\s+(?:(?:movie|film|web|news)\s+)?(?:sources|results|releases|headlines)[?!.]*$",
            r"^(?:give me|show me|list)\s+(?:a\s+)?tabular\s+list\s+of\s+(?:latest|recent|current)\s+(?:web|news|movie)\s+(?:sources|results|headlines)[?!.]*$",
            r"^(?:latest|current|recent|new)\s+(?:(?:movie|film|web|news)\s+)?(?:movies|films|releases|news|headlines|sources|results)\s+(?:in|as)\s+(?:a\s+)?table[?!.]*$",
            # Explicit current-film queries require live discovery. Ordinary
            # recommendations and film analysis stay in model conversation.
            r"^(?:what(?:'s| is)|show me|find|list|tell me about)\s+(?:the\s+)?(?:latest|new|recent|currently playing)\s+(?:movies|films)(?:\s+(?:in|at|on|for)\s+[\w .'-]+)?[?!.]*$",
            r"^(?:latest|new|recent)\s+(?:movies|films)(?:\s+(?:in theaters|in cinemas|on streaming|released this week))?[?!.]*$",
            r"^(?:what(?:'s| is)|show me|find|list)\s+(?:the\s+)?(?:latest|new|recent)\s+(?:movie|film)\s+(?:releases?|premieres?)(?:\s+.+)?[?!.]*$",
            r"\bsearch\s+(?:the\s+)?(?:web|internet|online)\b",
            r"\bweb\s+search\b",
            r"\blook\s+(?:it\s+)?up\s+online\b",
            r"\blook\s+online\s+(?:for|at)\b",
            r"^(?:(?:please\s+)?(?:can|could|would)\s+you\s+(?:please\s+)?)?(?:please\s+)?research\s+(?!.*\b(?:my|our|private|internal|confidential|this\s+(?:file|document|attachment|codebase|repo))\b).{3,200}$",
            r"^(?:what(?:'s| is)|tell me|show me)\s+(?:the\s+)?(?:latest|current|recent|breaking)\s+(?:in|from|about|on|for)\s+[\w .'-]+\s+(?:news|headlines|updates?)[?!.]*$",
            r"^(?:what(?:'s| is)|tell me|show me)\s+(?:the\s+)?(?:latest|current|recent|breaking)\s+(?:news|headlines|updates?)\s+(?:in|from|about|on|for)\s+[\w .'-]+[?!.]*$",
            # Public news phrased with "of"; never export private resource targets.
            r"^(?:what(?:'s| is)|tell me|show me)\s+(?:the\s+)?(?:latest|current|recent|breaking)\s+(?:news|headlines)\s+of\s+(?!.*\b(?:my|our|your|his|her|their|its|mine|ours|yours|hers|theirs|private|internal|confidential|this)\b)[\w .'-]+[?!.]*$",
            r"^(?:what(?:'s| is)\s+)?happening\s+(?:right\s+now\s+)?(?:in|across|around)\s+[\w .'-]+[?!.]*$",
            r"^(?:any|what(?:'s| is)\s+the)\s+(?:breaking|latest|recent)\s+(?:news|headlines|updates?)\s+(?:from|in|about|on)\s+[\w .'-]+[?!.]*$",
            r"^(?:(?:please\s+)?(?:can|could|would)\s+you\s+(?:please\s+)?)?(?:please\s+)?find\s+(?:the\s+)?(?:current|latest|today'?s?)\s+(?:(?:[\w.+#-]+\s+){0,4})(?:news|results?|score|price|release|version|information)[?!.]*$",
            r"^(?:what(?:'s|\s+is)|which\s+is)\s+the\s+(?:current|latest)\s+(?:(?:[\w.+#-]+\s+){0,4})(?:news|result|score|price|release|version)[?!.]*$",
            r"^(?:what(?:'s|\s+is)|which\s+is)\s+the\s+(?:current|latest)\s+(?:news|result|score|price|release|version)\s+(?:about|of|for)\s+[\w.+#-]+(?:\s+[\w.+#-]+){0,3}[?!.]*$",
            r"^(?:latest|current|today'?s?)\s+(?:news|results?|score|price|release|version)(?:\s+(?:on|about|of|for)\s+[\w.+#-]+(?:\s+[\w.+#-]+){0,3})?[?!.]*$",
            r"^(?:latest|current)\s+(?:[A-Za-z][\w.+#-]*\s+){1,3}updates?[?!.]*$",
            r"^(?:latest|current)\s+updates?\s+(?:on|about|for)\s+[A-Za-z][\w.+#-]*(?:\s+[A-Za-z][\w.+#-]*){0,3}[?!.]*$",
            r"^(?:latest|current)\s+(?:(?:[\w.+#-]+\s+){1,4})(?:news|results?|score|price|release|version)(?:\s+(?:on|about|of|for)\s+[\w.+#-]+(?:\s+[\w.+#-]+){0,3})?[?!.]*$",
        ],
        "required_capability": "web.search",
        "preferred_plugin": "intelligent-search",
        "handler": "web_search",
        "plugin_mode": "general",
        "fallback_tool": "search",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
    "search.weather": {
        "triggers": ["weather", "forecast", "temperature", "rain today"],
        "patterns": [
            r"^what(?:'s|\s+is)\s+(?:the\s+)?weather(?:\s+(?:in|for)\s+.+)?[?!.]*$",
            r"^what(?:'s|\s+is)\s+(?:the\s+)?weather\s+like(?:\s+(?:in|for)\s+.+)?[?!.]*$",
            r"^what(?:'s|\s+is)\s+(?:the\s+)?forecast(?:\s+(?:for|in)\s+.+)?[?!.]*$",
            r"\bwhat\s+will\s+the\s+weather\s+be\s+(?:in|for)\s+.+$",
            r"^how(?:'s|\s+is)\s+(?:the\s+)?weather(?:\s+(?:in|for)\s+.+)?[?!.]*$",
            r"^weather[?!.]*$",
            r"\bweather\s+(?:in|for|today|tonight|tomorrow|this\s+week)\b",
            r"^forecast\s+(?:today|tonight|tomorrow|this\s+week)[?!.]*$",
            r"\b(?:current|today'?s?|tonight'?s?|tomorrow'?s?)\s+(?:weather|forecast|temperature)\b",
            r"\btemperature\s+(?:in|at|outside|today|tonight|tomorrow)\b",
            r"\b(?:will|is|does)\s+it\s+(?:rain|snow)\b",
            r"\b(?:rain|snow|storm|precipitation)\s+(?:today|tonight|tomorrow|this\s+week)\b",
        ],
        "required_capability": "web.search",
        "preferred_plugin": "intelligent-search",
        "handler": "web_search",
        "plugin_mode": "weather",
        "fallback_tool": "search",
        "requires_live_data": True,
        "allow_llm_only": False,
    },
}


_CONCEPTUAL_TIME_SUBJECTS = {
    "literature",
    "mechanics",
    "physics",
    "systems",
    "computing",
    "philosophy",
    "music",
    "history",
    "theory",
}


_LOCATION_CONNECTORS = {
    "al",
    "bin",
    "da",
    "das",
    "de",
    "del",
    "do",
    "dos",
    "du",
    "la",
    "las",
    "le",
    "los",
    "of",
    "the",
    "van",
    "von",
}


def _looks_like_location_phrase(value: str) -> bool:
    raw = " ".join((value or "").strip().split()).strip(" ,")
    if not raw or len(raw) > 160:
        return False

    # IANA timezone and common UTC/GMT offset forms are explicit clock targets.
    if re.fullmatch(r"[A-Za-z_]+/[A-Za-z_+-]+", raw):
        return True
    if re.fullmatch(r"(?:UTC|GMT)(?:[+-]\d{1,2}(?::\d{2})?)?", raw, re.IGNORECASE):
        return True

    tokens = [
        token.strip(".'’_-")
        for token in re.split(r"[\s,]+", raw)
        if token.strip(".'’_-")
    ]
    if not tokens or any(not token[0].isalpha() for token in tokens):
        return False

    if re.fullmatch(r"(?:Q[1-4]|FY\d{2,4})", raw, flags=re.IGNORECASE):
        return False

    # A one-token shorthand must look like a proper place name. This keeps
    # "Detroit weather" while rejecting conceptual subjects such as
    # "election forecast" or "time in literature".
    if len(tokens) == 1:
        return (
            tokens[0].lower() not in _CONCEPTUAL_TIME_SUBJECTS
            and (
                tokens[0][:1].isupper()
                or tokens[0][:1].lower() == tokens[0][:1].upper()
            )
        )

    # Comma-delimited place strings and title-cased proper names are positive
    # location shapes. Lowercase conceptual phrases are deliberately rejected.
    if "," in raw:
        return True
    return all(
        token[:1].isupper()
        or token[:1].lower() == token[:1].upper()
        or (index > 0 and token.lower() in _LOCATION_CONNECTORS)
        for index, token in enumerate(tokens)
    )


def weather_query_has_explicit_location(query: str) -> bool:
    """Detect explicitly named forecast places at the CORTEX ingress boundary.

    This only decides whether private-memory location resolution is needed.
    Provider search and geographic validation remain downstream authorities.
    """
    raw = " ".join(str(query or "").strip().split()).rstrip("?!.")
    named_place = re.search(
        r"\b(?:weather(?:\s+like)?|forecast|temperature)\s+(?:in|for|at)\s+"
        r"(?P<location>[A-Za-z][A-Za-z0-9 ,.'-]{0,110})$",
        raw,
        flags=re.IGNORECASE,
    )
    if named_place and _looks_like_location_phrase(named_place.group("location")):
        return True
    return _looks_like_location_first_weather(query) or _looks_like_forecast_target(query)


def _looks_like_shorthand_time(query: str) -> bool:
    raw = " ".join((query or "").strip().split()).rstrip("?")
    match = re.fullmatch(r"time\s+in\s+(?P<location>.+)", raw, flags=re.IGNORECASE)
    if not match:
        return False
    return _looks_like_location_phrase(match.group("location"))


def _looks_like_forecast_target(query: str) -> bool:
    raw = " ".join((query or "").strip().split()).rstrip("?!.")
    match = re.fullmatch(r"forecast\s+(?:for|in)\s+(.+)", raw, re.IGNORECASE)
    return bool(match and _looks_like_location_phrase(match.group(1)))


def _looks_like_location_first_weather(query: str) -> bool:
    raw = " ".join((query or "").strip().split()).rstrip("?!.")
    # Interrogative openings are not place names: "What's the weather?"
    # must request authorized location context, not invent "What's the".
    if re.match(r"^(?:what(?:'s|\s+is)|how(?:'s|\s+is)|where|will|is|does)\b", raw, re.IGNORECASE):
        return False
    match = re.fullmatch(
        r"(?P<location>.+?)\s+(?:weather|forecast)",
        raw,
        flags=re.IGNORECASE,
    )
    if not match:
        return False
    location = match.group("location")
    suffix = raw[match.end("location"):].strip().lower()
    # A bare forecast is ambiguous (finance, elections, demand). Require a
    # preposition or explicit weather noun before using the weather executor.
    if suffix == "forecast":
        return False
    return _looks_like_location_phrase(location)


@dataclass(frozen=True, slots=True)
class RequestOutcomeEvidence:
    """Outcome-oriented cognitive evidence; never an authorization grant."""

    user_goal: str
    requested_outcome: str
    freshness_required: bool = False
    execution_required: bool = False
    mutation_requested: bool = False
    llm_only_sufficient: bool = True
    temporal_window: Optional[str] = None
    subject: Optional[str] = None
    no_web_requested: bool = False


@dataclass(slots=True)
class CapabilityDecision:
    intent: str
    confidence: float
    requires_tool: bool
    requires_live_data: bool
    subtype: Optional[str] = None
    capability: Optional[str] = None
    preferred_plugin: Optional[str] = None
    handler: Optional[str] = None
    allow_llm_only: bool = True
    requires_chat_capable_model: bool = True
    missing_requirements: List[str] = field(default_factory=list)
    outcome_evidence: Optional[RequestOutcomeEvidence] = None
    recurring_briefing: Optional[RecurringBriefingRequest] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)



@dataclass(frozen=True, slots=True)
class PluginInspectionRequest:
    """CORTEX recognition only, never an execution or authorization grant."""

    operation: str
    target: Optional[str] = None
    requested_action: Optional[str] = None
    goal: Optional[str] = None


_PLUGIN_LOOKUP_PATTERNS = (
    (
        "setup",
        re.compile(
            r"^(?:please\s+)?(?:set\s*up|connect|configure|link)\s+"
            r"(?:(?:my|the)\s+)?(?:plugin\s+)?"
            r"(?P<target>[a-z][a-z0-9 _-]{1,64}?)"
            r"(?:\s+(?:plugin|integration))?[?!.]*$",
            re.IGNORECASE,
        ),
    ),
    (
        "resume",
        re.compile(
            r"^(?:please\s+)?(?:continue|resume)\s+(?:setting\s+up|configuring|connecting)\s+"
            r"(?:(?:my|the)\s+)?(?P<target>[a-z][a-z0-9 _-]{1,64}?)[?!.]*$",
            re.IGNORECASE,
        ),
    ),
    (
        "status",
        re.compile(
            r"^(?:is|has)\s+my\s+(?P<target>[a-z][a-z0-9 _-]{1,64}?)\s+"
            r"(?:connected|configured|ready|installed|enabled|been\s+set\s+up)[?!.]*$",
            re.IGNORECASE,
        ),
    ),
    (
        "features",
        re.compile(
            r"^(?:what\s+can|which\s+features\s+can)\s+my\s+"
            r"(?P<target>[a-z][a-z0-9 _-]{1,64}?)\s+"
            r"(?:plugin\s+)?(?:do|use|provide)[?!.]*$",
            re.IGNORECASE,
        ),
    ),
    (
        "status",
        re.compile(
            r"^(?P<target>[a-z][a-z0-9 _-]{1,64}?)\s+plugin\s+"
            r"(?:status|readiness|features)[?!.]*$",
            re.IGNORECASE,
        ),
    ),
)


# This recognition contract is shared by every installed plugin. It classifies
# the user's requested lifecycle/action purpose but grants only catalog reads.
# Actual mutations and invocation must obtain fresh, action-specific authority.
_PLUGIN_ACTION_PATTERNS = (
    re.compile(
        r"^(?:please\s+)?(?P<action>enable|disable|activate|deactivate|"
        r"install|uninstall|remove|update|upgrade)\s+"
        r"(?:(?:my|the|installed)\s+)?(?:plugin\s+)?"
        r"(?P<target>[a-z][a-z0-9 _-]{1,64}?)"
        r"(?:\s+(?:plugin|integration))?[?!.]*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:please\s+)?(?P<action>use|invoke|run)\s+"
        r"(?:(?:my|the|installed)\s+)?(?:plugin\s+)?"
        r"(?P<target>[a-z][a-z0-9 _-]{1,64}?)"
        r"(?:\s+plugin)?\s+(?:to|for)\s+(?P<goal>.+)$",
        re.IGNORECASE,
    ),
)

_PLUGIN_DISCOVERY = re.compile(
    r"^(?:which|what)\s+(?:of\s+the\s+)?(?:installed\s+|available\s+)?"
    r"plugins?\s+(?:can|could|should)\s+(?:i|you|karen)\s+"
    r"(?:use\s+)?(?:to|for)\s+.+[?!.]*$",
    re.IGNORECASE,
)

_PLUGIN_INVENTORY = re.compile(
    r"^(?:(?:please\s+)?(?:show|list)(?:\s+me)?\s+(?:my|the|available|installed)\s+plugins"
    r"|(?:which|what)\s+plugins\s+(?:are\s+(?:installed|available)|can\s+you\s+use|do\s+i\s+have)"
    r"|what\s+plugins\s+do\s+i\s+have)[?!.]*$",
    re.IGNORECASE,
)


def parse_plugin_inspection_request(query: str) -> Optional[PluginInspectionRequest]:
    """Match explicit plugin setup/status talk without inferring authority.

    The target is only a catalog lookup hint. Runtime resolves it against
    installed manifests and never executes a named plugin from this request.
    """
    raw = " ".join(str(query or "").strip().split())
    if not raw or len(raw) > 160:
        return None
    if _PLUGIN_INVENTORY.fullmatch(raw):
        return PluginInspectionRequest(operation="list")
    if _PLUGIN_DISCOVERY.fullmatch(raw):
        return PluginInspectionRequest(operation="discover")
    for action_pattern in _PLUGIN_ACTION_PATTERNS:
        match = action_pattern.fullmatch(raw)
        if match is None:
            continue
        action = match.group("action").casefold()
        if action in {
            "enable", "disable", "activate", "deactivate",
            "install", "uninstall", "remove", "update", "upgrade",
        } and not re.search(r"\b(?:plugins?|integrations?)\b", raw, re.IGNORECASE):
            # "Update about the latest news ..." is public search prose, not
            # an explicit plugin lifecycle command. Lifecycle changes must name
            # a plugin or integration noun explicitly.
            return None
        target = match.group("target").strip(" .?!")
        # A bounded, explicitly named plugin is mandatory. Compound provider
        # actions are not silently reduced to catalog inspection.
        if (
            not target
            or re.search(r"\b(?:and|then|with\s+(?:token|secret|password))\b", target, re.I)
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9 _-]{1,64}", target)
        ):
            return None
        if action in {"use", "invoke", "run"}:
            goal = match.group("goal") or ""
            if not 1 <= len(goal.strip()) <= 240:
                return None
            return PluginInspectionRequest(
                operation="use", target=target, requested_action="execute",
                goal=goal.strip(),
            )
        return PluginInspectionRequest(
            operation="manage", target=target, requested_action=action,
        )
    if re.fullmatch(
        r"(?:please\s+)?(?:continue|resume)\s+setting\s+it\s+up[?!.]*",
        raw,
        flags=re.IGNORECASE,
    ):
        return PluginInspectionRequest(operation="resume")
    for operation, pattern in _PLUGIN_LOOKUP_PATTERNS:
        match = pattern.fullmatch(raw)
        if match is not None:
            target = match.group("target").strip(" .?!")
            # Never downgrade compound requests with possible side effects
            # into an apparently harmless setup inspection.
            compound = re.search(
                r"\b(?:and|then|send|message|delete|share|post|execute|"
                r"run|with\s+(?:token|password|secret)|for\s+someone)\b",
                target, flags=re.IGNORECASE,
            )
            if (
                target
                and not compound
                and re.fullmatch(r"[A-Za-z][A-Za-z0-9 _-]{1,64}", target)
            ):
                return PluginInspectionRequest(operation=operation, target=target)
    return None


def _plugin_inspection_decision(
    request: PluginInspectionRequest, *, confidence: float
) -> CapabilityDecision:
    """Return a single read-only admission contract for plugin preflight."""
    route = CAPABILITY_ROUTES["plugin.inspect"]
    return CapabilityDecision(
        intent="plugin.inspect",
        subtype=request.operation,
        confidence=confidence,
        requires_tool=True,
        requires_live_data=True,
        capability=str(route["required_capability"]),
        allow_llm_only=False,
        requires_chat_capable_model=False,
    )


_NO_WEB_RESTRICTION = re.compile(
    r"\b(?:without\s+(?:searching|using|going|browsing|looking(?:\s+it\s+up)?)\s+"
    r"(?:online|the\s+web|the\s+internet|web\s+search)|"
    r"don'?t\s+search\s+(?:online|the\s+web|the\s+internet)|"
    r"do\s+not\s+search\s+(?:online|the\s+web|the\s+internet)|"
    r"without\s+(?:web\s+search|browsing)|"
    r"(?:don'?t|do\s+not)\s+(?:browse(?:\s+(?:online|the\s+web|the\s+internet))?|"
    r"use\s+(?:web\s+search|the\s+web|the\s+internet))|"
    r"no\s+web\s+search|offline\s+only|from\s+memory\s+only)\b",
    re.IGNORECASE,
)

_ATTRIBUTED_SPEECH_PREFIX = re.compile(
    r"^(?:he|she|they|someone|a\s+user|the\s+user|my\s+friend)\s+"
    r"(?:said|asked|wrote|replied|quoted)\b",
    re.IGNORECASE,
)

_EDUCATIONAL_OR_CODE_REQUEST = re.compile(
    r"^(?:please\s+)?(?:"
    r"(?:explain|describe|summarize)\s+(?:the\s+)?(?:history|background|origin|concept|theory)\b"
    r"|teach\s+me\s+how\s+to\b"
    r"|(?:write|show|give)\s+(?:me\s+)?(?:a\s+)?(?:python|javascript|typescript|java|rust|go|c\+\+|sql|bash|code|script)\b"
    r")",
    re.IGNORECASE,
)

_LEADING_COURTESY = re.compile(
    r"^(?:please|hey\s+karen|karen)(?:[,\s]+|$)",
    re.IGNORECASE,
)

_REQUEST_ENVELOPE_PREFIX = re.compile(
    r"^(?:"
    r"(?:can|could|would)\s+you\s+(?:please\s+)?(?:get|give|tell|show|find|fetch|bring|pull\s+up)\s+(?:me\s+)?"
    r"|i\s+(?:want|need)\s+(?:to\s+(?:see|know|hear|get|read)\s+)?"
    r"|i(?:'d|\s+would)\s+like\s+(?:to\s+(?:see|know|hear|get|read)\s+)?"
    r"|(?:give|get|bring|show|tell)\s+me\s+"
    r"|(?:what(?:'s|\s+is|\s+are)|is\s+there|are\s+there)\s+"
    r"|any\s+"
    r")",
    re.IGNORECASE,
)

_PUBLIC_CURRENT_INFO_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "latest",
        re.compile(
            r"^(?:the\s+)?(?P<window>latest|current|recent|breaking|today'?s?|live)\s+"
            r"(?:news|headlines|current\s+events|events|developments|updates?|stories|happenings)"
            r"(?:\s+(?:about|on|in|from|out\s+of|for|around|across)\s+(?P<subject>[^?!.]{2,120}))?"
            r"[?!.]*$",
            re.IGNORECASE,
        ),
    ),
    (
        "today",
        re.compile(
            r"^(?:the\s+)?current\s+events"
            r"(?:\s+(?:in|around|across|for|about|from)\s+(?P<subject>[^?!.]{2,120}))?"
            r"[?!.]*$",
            re.IGNORECASE,
        ),
    ),
    (
        "today",
        re.compile(
            r"^(?P<subject>[a-z][a-z0-9 .'-]{1,60})\s+"
            r"(?:latest\s+)?(?:news|headlines|current\s+events|events|updates?)\s+"
            r"(?P<window>today|right\s+now|this\s+week|live)[?!.]*$",
            re.IGNORECASE,
        ),
    ),
    (
        "now",
        re.compile(
            r"^(?:what(?:'s|\s+is)\s+)?(?:happening|going\s+on)\s+"
            r"(?:right\s+now\s+)?(?:in|around|across)\s+(?P<subject>[^?!.]{2,120})"
            r"[?!.]*$",
            re.IGNORECASE,
        ),
    ),
)

_TRAILING_TIME_WINDOW = re.compile(
    r"\s+(?P<window>today|right\s+now|this\s+week|this\s+morning|this\s+weekend|tonight)$",
    re.IGNORECASE,
)

_TASK_ACTION_PREFIX = re.compile(
    r"^(?:(?:i\s+(?:want|need)\s+(?:you\s+to\s+)?|i(?:'d|\s+would)\s+like\s+(?:you\s+to\s+)?|(?:can|could|would)\s+you\s+(?:please\s+)?)?)"
    r"(?:create|make|run|start|set\s+up)\b",
    re.IGNORECASE,
)

_POLITE_PLANNER_CREATE_PATTERN = re.compile(
    r"^(?:i\s+(?:want|need)\s+(?:you\s+to\s+)?|i(?:'d|\s+would)\s+like\s+(?:you\s+to\s+)?|(?:can|could|would)\s+you\s+(?:please\s+)?)"
    r"(?:create|add|make)\s+(?:me\s+)?(?:a\s+)?(?:simple\s+|personal\s+)?(?:task|commitment)\s+(?:to|for)\s+\S",
    re.IGNORECASE,
)


def _strip_leading_courtesy(text: str) -> str:
    value = text.strip()
    for _ in range(3):
        updated = _LEADING_COURTESY.sub("", value, count=1).strip()
        if updated == value:
            break
        value = updated
    return value


_COMPOUND_SIDE_EFFECT = re.compile(
    r"\b(?:"
    r"send\s+(?:an?\s+)?(?:email|message|slack|sms|notification)"
    r"|email\s+(?:it|them|this|me|to)"
    r"|delete|remove|drop|wipe|post\s+to|publish"
    r")\b",
    re.IGNORECASE,
)


def _has_compound_side_effect(q: str) -> bool:
    return bool(q and _COMPOUND_SIDE_EFFECT.search(q))


def _is_quoted_or_attributed_request(query: str) -> bool:
    raw = str(query or "").strip()
    if not raw:
        return False
    if len(raw) >= 2 and raw[0] in ('"', "'", "\u201c") and raw.rstrip("?!.")[-1:] in ('"', "'", "\u201d"):
        return True
    return bool(
        _ATTRIBUTED_SPEECH_PREFIX.match(raw)
        and any(ch in raw for ch in ('"', "\u201c"))
    )


def _is_educational_or_code_request(q: str) -> bool:
    return bool(q and _EDUCATIONAL_OR_CODE_REQUEST.search(q))


def _has_no_web_restriction(q: str) -> bool:
    return bool(q and _NO_WEB_RESTRICTION.search(q))


def _is_private_resource_query(q: str) -> bool:
    has_private_owner = bool(re.search(
        r"\b(?:my|our|your|his|her|their|its|mine|ours|yours|hers|theirs|"
        r"private|internal|confidential)\b",
        q,
    ))
    if not has_private_owner:
        return False
    return bool(re.search(
        r"\b(?:project|repo|codebase|file|document|workspace|account|notes|"
        r"tasks?|team|company|update|updates|status|latest|developments?|"
        r"happening|going\s+on)\b",
        q,
    ))


def _resolve_public_current_info_outcome(
    query: str,
    q: str,
    *,
    confidence: float,
) -> Optional[CapabilityDecision]:
    """Resolve general natural-language requests for current public information."""
    if (
        not q
        or len(q) > 300
        or _is_quoted_or_attributed_request(query)
        or _is_educational_or_code_request(q)
        or _is_private_resource_query(q)
        or _has_compound_side_effect(q)
    ):
        return None

    no_web = _has_no_web_restriction(q)
    core = _NO_WEB_RESTRICTION.sub("", q).strip(" ,.;:!?")
    core = _strip_leading_courtesy(" ".join(core.split()))
    stripped = _REQUEST_ENVELOPE_PREFIX.sub("", core, count=1).strip()

    for default_window, pattern in _PUBLIC_CURRENT_INFO_PATTERNS:
        match = pattern.fullmatch(stripped) or pattern.fullmatch(core)
        if match is None:
            continue
        raw_subject = (match.groupdict().get("subject") or "").strip(" ,.;:!?")
        window = (match.groupdict().get("window") or default_window).strip()
        if raw_subject:
            trailing = _TRAILING_TIME_WINDOW.search(raw_subject)
            if trailing is not None:
                window = trailing.group("window").strip()
                raw_subject = raw_subject[:trailing.start()].strip(" ,.;:!?")
        subject = raw_subject or None
        if no_web:
            return CapabilityDecision(
                intent="general.chat",
                subtype="no_web_freshness_disclosure",
                confidence=confidence,
                requires_tool=False,
                requires_live_data=False,
                allow_llm_only=True,
                requires_chat_capable_model=True,
                outcome_evidence=RequestOutcomeEvidence(
                    user_goal="respect_no_web_constraint",
                    requested_outcome="disclose_freshness_without_web",
                    freshness_required=True,
                    execution_required=False,
                    mutation_requested=False,
                    llm_only_sufficient=True,
                    temporal_window=window,
                    subject=subject,
                    no_web_requested=True,
                ),
            )
        route = CAPABILITY_ROUTES["search.general"]
        return CapabilityDecision(
            intent="search.general",
            confidence=max(confidence, 0.85),
            requires_tool=True,
            requires_live_data=True,
            capability=route.get("required_capability"),
            preferred_plugin=route.get("preferred_plugin"),
            handler=route.get("handler"),
            requires_chat_capable_model=False,
            allow_llm_only=False,
            outcome_evidence=RequestOutcomeEvidence(
                user_goal="retrieve_current_information",
                requested_outcome="current_news_or_events",
                freshness_required=True,
                execution_required=True,
                mutation_requested=False,
                llm_only_sufficient=False,
                temporal_window=window,
                subject=subject,
                no_web_requested=False,
            ),
        )
    return None


def _resolve_task_outcome(
    query: str,
    q: str,
    *,
    confidence: float,
) -> Optional[CapabilityDecision]:
    """Distinguish bounded autonomous task demonstrations from personal planner tasks."""
    if (
        not q
        or len(q) > 300
        or _is_quoted_or_attributed_request(query)
        or _is_educational_or_code_request(q)
    ):
        return None
    normalized = _strip_leading_courtesy(q)
    if (
        _has_compound_side_effect(normalized)
        or re.search(r"\b(?:daily|recurring|every\s*day|example\s+of)\b", normalized)
    ):
        return None
    if (
        _TASK_ACTION_PREFIX.match(normalized) is not None
        and re.search(r"\b(?:task|job|workflow)\b", normalized) is not None
        and re.search(r"\b(?:monitor|autonomously|autonomous|showcase|demonstrate)\b", normalized) is not None
    ):
        return CapabilityDecision(
            intent="runtime.inspect",
            subtype="autonomous_task_demonstration",
            confidence=max(confidence, 0.85),
            requires_tool=True,
            requires_live_data=True,
            capability="runtime.inspect",
            allow_llm_only=False,
            requires_chat_capable_model=False,
            outcome_evidence=RequestOutcomeEvidence(
                user_goal="demonstrate_autonomous_task",
                requested_outcome="bounded_capability_demonstration",
                freshness_required=True,
                execution_required=True,
                mutation_requested=False,
                llm_only_sufficient=False,
            ),
        )
    if _POLITE_PLANNER_CREATE_PATTERN.match(normalized) is not None:
        return CapabilityDecision(
            intent="planner.create",
            confidence=max(confidence, 0.85),
            requires_tool=True,
            requires_live_data=True,
            capability="planner.create",
            allow_llm_only=False,
            requires_chat_capable_model=False,
            outcome_evidence=RequestOutcomeEvidence(
                user_goal="create_personal_task",
                requested_outcome="durable_planner_task",
                freshness_required=True,
                execution_required=True,
                mutation_requested=True,
                llm_only_sufficient=False,
            ),
        )
    return None


_CONVERSATIONAL_AUTOMATION_NON_REQUEST = re.compile(
    r"^(?:how\s+(?:do|can|would|should)\s+i|what\b|which\b|why\b|when\s+(?:should|do)\b|"
    r"explain\b|describe\b|i\s+need\s+help\b|do\s+not\b|don't\b|never\b)",
    re.IGNORECASE,
)

_CONVERSATIONAL_AUTOMATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Bare task / automation initiation ("Create a task", "Let's create a task").
    re.compile(
        r"^(?:(?:i\s+(?:want|need)\s+to|i(?:'d|\s+would)\s+like\s+to|let'?s|let\s+us|"
        r"(?:can|could|would)\s+(?:you|we)(?:\s+please)?)\s+)?"
        r"(?:create|add|schedule|set\s+up)\s+"
        r"(?:(?:a|an|me\s+a)\s+)?(?:(?:new|daily|recurring|scheduled)\s+)?"
        r"(?:tasks?|automations?|cron\s+jobs?)[?!.]*$",
        re.IGNORECASE,
    ),
    # Plural or natural task creation ("Create tasks for daily curation", etc.).
    re.compile(
        r"^(?:(?:i\s+(?:want|need)(?:\s+to)?|i(?:'d|\s+would)\s+like(?:\s+to)?|let'?s|let\s+us|"
        r"(?:can|could|would)\s+(?:you|we)(?:\s+please)?)\s+)?"
        r"(?:create|add|schedule|set\s+up)\s+"
        r"(?:(?:a|an|me\s+a)\s+)?(?:(?:daily|recurring|scheduled)\s+)?tasks?\s+(?:to|for)\s+"
        r"(?=.*\b(?:daily|recurring|every\s*day|curation|briefing|schedule)\b).+$",
        re.IGNORECASE,
    ),
    # Pre-modified task phrases ("create a daily detroit news curation task").
    re.compile(
        r"^(?:(?:i\s+(?:want|need)(?:\s+to)?|i(?:'d|\s+would)\s+like(?:\s+to)?|let'?s|let\s+us|"
        r"(?:can|could|would)\s+(?:you|we)(?:\s+please)?)\s+)?"
        r"(?:create|add|schedule|set\s+up)\s+"
        r"(?:(?:a|an|me\s+a)\s+)?(?:daily|recurring|scheduled)\s+.+\s+"
        r"(?:tasks?|automations?|jobs?)[?!.]*$",
        re.IGNORECASE,
    ),
    # Direct recurring setup ("Set up daily Detroit news curation", "Schedule daily briefing").
    re.compile(
        r"^(?:(?:i\s+(?:want|need)\s+to|i(?:'d|\s+would)\s+like\s+to|let'?s|let\s+us|"
        r"(?:can|could|would)\s+(?:you|we)(?:\s+please)?)\s+)?"
        r"(?:schedule|set\s+up|create|automate)\s+(?:a\s+|an\s+)?"
        r"(?:daily|recurring)\s+(?!example\b).+$",
        re.IGNORECASE,
    ),
)


def parse_recurring_briefing_request(query: Any) -> Optional[RecurringBriefingRequest]:
    """Resolve a bounded desire + deliverable + cadence + subject expression.

    This is a proposal selector only. It cannot authorize or schedule an action.
    Preserve the subject verbatim and reject compound instructions.
    """
    if not isinstance(query, str) or not 1 <= len(query) <= 300:
        return None
    if _is_quoted_or_attributed_request(query) or _is_educational_or_code_request(query.casefold()):
        return None
    if any(ord(char) < 32 for char in query):
        return None
    expression = re.fullmatch(
        r"\s*(?:(?:please\s+)?(?:give|send|provide)\s+me|"
        r"i\s+(?:want|need|would\s+like)|i(?:'d|’d)\s+like)\s+"
        r"(?:a\s+|an\s+)?(?P<daily>daily\s+)?"
        r"(?P<deliverable>briefing|update|digest|summary|report)\s+"
        r"(?:about|on|of)\s+(?P<subject>.+?)"
        r"(?P<cadence>\s+(?:every\s+(?:day|morning)|daily))?[?.!]*\s*",
        query, re.IGNORECASE,
    )
    if expression is None or not (expression["daily"] or expression["cadence"]):
        return None
    subject = expression["subject"].strip()
    if not subject or re.search(
        r"[;\n]|\b(?:do\s+not|don't|never|instead|then|"
        r"and\s+(?:send|create|run|schedule|delete|execute|publish))\b",
        subject, re.IGNORECASE,
    ):
        return None
    return RecurringBriefingRequest(
        purpose=f"{expression['deliverable'].capitalize()} about {subject}",
    )


def _resolve_automation_creation_intent(
    query: str,
    q: str,
    *,
    confidence: float,
) -> Optional[CapabilityDecision]:
    """Recognize conversational or plural automation creation requests without granting writes."""
    if (
        not q
        or len(q) > 300
        or _is_quoted_or_attributed_request(query)
        or _is_educational_or_code_request(q)
    ):
        return None
    normalized = _strip_leading_courtesy(q)
    if (
        not normalized
        or _has_compound_side_effect(normalized)
        or _CONVERSATIONAL_AUTOMATION_NON_REQUEST.match(normalized) is not None
    ):
        return None
    if any(pattern.fullmatch(normalized) is not None for pattern in _CONVERSATIONAL_AUTOMATION_PATTERNS):
        route = CAPABILITY_ROUTES["automation.create"]
        return CapabilityDecision(
            intent="automation.create",
            confidence=confidence,
            requires_tool=True,
            requires_live_data=bool(route.get("requires_live_data", True)),
            capability=str(route.get("required_capability") or "automation.create"),
            allow_llm_only=False,
            requires_chat_capable_model=False,
            outcome_evidence=RequestOutcomeEvidence(
                user_goal="create_recurring_automation",
                requested_outcome="governed_automation_schedule",
                freshness_required=True,
                execution_required=True,
                mutation_requested=True,
                llm_only_sufficient=False,
            ),
        )
    return None


# Standalone authoring is distinct from planner commitments and recurring
# automation. Explicit scope is required; an objective is inert task data.
_STANDALONE_TASK_PREFIX = re.compile(
    r"^(?:(?:can|could|would)\s+you\s+(?:please\s+)?)?"
    r"(?:save|create|add)\s+(?:(?:a|an)\s+)?(?:standalone|agent)\s+task\b",
    re.IGNORECASE,
)
_STANDALONE_TASK_FIELDS = re.compile(
    r"^\s+(?:to|for)\s+(?P<purpose>.+?)\s+(?:using|with)\s+"
    r"(?:the\s+)?agent\s+(?P<agent>[A-Za-z0-9_.-]{1,96})"
    r"(?:\s*;\s*acceptance\s+criteria\s*:\s*(?P<criteria>.+))?\s*$",
    re.IGNORECASE,
)


def is_standalone_task_proposal_request(query: Any) -> bool:
    if not isinstance(query, str) or _is_quoted_or_attributed_request(query):
        return False
    return _STANDALONE_TASK_PREFIX.match(_strip_leading_courtesy(query)) is not None


def parse_standalone_task_proposal_request(query: Any) -> Optional[Dict[str, str]]:
    """Bounded explicit authoring syntax, not execution or scheduling consent."""
    if not is_standalone_task_proposal_request(query) or len(query.strip()) > 4000:
        return None
    if any(ord(ch) < 32 and ch not in "\n\t\r" for ch in query):
        return None
    normalized = " ".join(_strip_leading_courtesy(query).split())
    prefix = _STANDALONE_TASK_PREFIX.match(normalized)
    if prefix is None:
        return None
    fields = _STANDALONE_TASK_FIELDS.fullmatch(normalized[prefix.end():])
    if fields is None:
        return None
    purpose = fields["purpose"].strip()
    criteria = (fields["criteria"] or "").strip()
    if (
        not 1 <= len(purpose) <= 500 or len(criteria) > 4000
        or any(ord(ch) < 32 for ch in purpose + criteria)
        or re.search(r"\b(?:daily|recurring|every\s+day|weekly|monthly|cron)\b", purpose, re.IGNORECASE)
        or re.search(r"\b(?:and|then)\s+(?:run|execute|schedule|start)\b", purpose + " " + criteria, re.IGNORECASE)
        or ";" in purpose
    ):
        return None
    return {"purpose": purpose, "primary_agent": fields["agent"], "acceptance_criteria": criteria}


def purpose_requires_live_search(text: str) -> bool:
    """Whether a task objective names public, time-sensitive information.

    Owned here because it is a routing property, not an authorization grant.
    Callers still pass typed retrieval options through the canonical runtime.
    """
    return bool(re.search(
        r"\b(?:news|headlines|curat|current\s+events|briefing|latest)\b",
        str(text or ""),
        re.IGNORECASE,
    ))


def resolve_capability_decision(
    query: str,
    *,
    confidence: float = 0.9,
    has_search_options: bool = False,
    research_continuation: bool = False,
) -> CapabilityDecision:
    # A deliverable description is content, never a nested action selector.
    if parse_owner_generated_text_request(query) is not None:
        return CapabilityDecision(
            intent=GENERATED_TEXT_ARTIFACT_CAPABILITY, confidence=confidence,
            requires_tool=False, requires_live_data=False,
            capability=GENERATED_TEXT_ARTIFACT_CAPABILITY,
            allow_llm_only=False, requires_chat_capable_model=True,
        )
    if is_standalone_task_proposal_request(query):
        return CapabilityDecision(
            intent="automation.task.propose", confidence=confidence,
            requires_tool=True, requires_live_data=True,
            capability="automation.task.propose", allow_llm_only=False,
            requires_chat_capable_model=False,
        )
    research_continuation = research_continuation and is_research_paper_followup(query)
    handoff_question = parse_research_handoff_question(query)
    if handoff_question is not None:
        query = handoff_question
    # Exact, owner-scoped artifact viewing outranks broad search and model intents.
    # A parsed identifier is a lookup request, not permission to read it.
    if handoff_question is None and parse_owner_code_artifact_view(query) is not None:
        return CapabilityDecision(
            intent="artifact.code.read", confidence=confidence,
            requires_tool=True, requires_live_data=True,
            capability="artifact.code.read", allow_llm_only=False,
            requires_chat_capable_model=False,
        )
    plugin_request = (
        parse_plugin_inspection_request(query) if handoff_question is None else None
    )
    # Explicit catalog discovery, use and lifecycle requests must outrank
    # unanchored generic search/weather patterns, but CORTEX grants no action.
    # Exception: an explicit capability request naming a specific plugin feature
    # (such as the time-query stopwatch) routes to that governed capability.
    q_prelim = " ".join(str(query or "").casefold().replace("’", "'").split())
    stopwatch_patterns = CAPABILITY_ROUTES["time.stopwatch"]["patterns"]
    is_explicit_stopwatch = any(
        re.search(pattern, q_prelim, flags=re.IGNORECASE)
        for pattern in stopwatch_patterns
    )
    explicit_plugin = (
        not is_explicit_stopwatch
        and plugin_request is not None
        and (
            plugin_request.operation in {"list", "discover", "use", "manage"}
            or re.search(r"\b(?:plugins?|integrations?)\b", query, re.IGNORECASE)
        )
    )
    if explicit_plugin and plugin_request is not None:
        return _plugin_inspection_decision(plugin_request, confidence=confidence)
    # Normalize surface spelling for matching only. Keep the original request
    # untouched for tool parameters, provenance and conversational evidence.
    # Common apostrophe omissions must not convert live-information questions
    # into model-only chat. This applies across all capability patterns.
    q = " ".join(str(query or "").casefold().replace("’", "'").split())
    q = re.sub(r"\b(what|who|where|when|why|how)s\b", r"\1's", q)
    # A user's private resource is not a public search target, even when a
    # sentence contains a freshness word such as "latest" or "update".
    private_update = bool(re.search(
        r"\b(?:my|our|your|his|her|their|its|mine|ours|yours|hers|theirs|private|internal|confidential)\b", q
    )) and bool(re.search(r"\b(?:update|updates|status)\b", q))

    # Contextual "happening" questions about private/application state are
    # not public news requests. Do not route them to external web search.
    private_happening = bool(re.search(
        r"\b(?:my|our|your|his|her|their|its|mine|ours|yours|hers|theirs|"
        r"private|internal|confidential|this)\b", q
    )) and bool(re.search(r"\b(?:happening|going on)\b", q))
    private_resource = private_update or private_happening or _is_private_resource_query(q)
    no_web_requested = _has_no_web_restriction(q)
    quoted_speech = _is_quoted_or_attributed_request(query)

    # Specialized routes use bounded intent patterns, not substring hits. This
    # keeps deterministic fallback available when Intelligence is offline while
    # avoiding hijacks such as "what time complexity..." or incidental "latest".
    briefing = parse_recurring_briefing_request(query) if handoff_question is None else None
    if briefing is not None:
        return CapabilityDecision(
            intent="automation.create", confidence=confidence,
            requires_tool=True, requires_live_data=True,
            capability="automation.create", recurring_briefing=briefing, allow_llm_only=False,
            requires_chat_capable_model=False,
            outcome_evidence=RequestOutcomeEvidence(
                user_goal="create_recurring_automation",
                requested_outcome="governed_automation_schedule",
                freshness_required=True, execution_required=True,
                mutation_requested=True, llm_only_sufficient=False,
            ),
        )

    for intent, config in CAPABILITY_ROUTES.items():
        if handoff_question is not None and intent != "search.general":
            continue
        if quoted_speech and handoff_question is None:
            continue
        patterns = config.get("patterns", [])
        matched = handoff_question is not None or any(
            re.search(pattern, q, flags=re.IGNORECASE)
            for pattern in patterns
        )
        if intent == "search.general" and (
            private_update
            or private_happening
            or (
                handoff_question is None
                and (private_resource or no_web_requested or _is_educational_or_code_request(q))
            )
        ):
            matched = False
        if intent == "time.current":
            matched = matched or _looks_like_shorthand_time(query)
        if intent == "search.weather":
            matched = (
                matched
                or _looks_like_location_first_weather(query)
                or _looks_like_forecast_target(query)
            )
            if handoff_question is None and no_web_requested:
                matched = False
        if matched:
            return CapabilityDecision(
                intent=intent,
                confidence=confidence,
                requires_tool=True,
                requires_live_data=bool(config.get("requires_live_data", False)),
                capability=config.get("required_capability"),
                preferred_plugin=config.get("preferred_plugin"),
                handler=config.get("handler"),
                requires_chat_capable_model=bool(config.get("allow_llm_only", False)),
                allow_llm_only=bool(config.get("allow_llm_only", False)),
                missing_requirements=(
                    ["location.current"]
                    if intent == "search.weather"
                    and not weather_query_has_explicit_location(query)
                    else []
                ),
            )

    # Outcome-oriented resolution for natural-language task demonstrations,
    # polite personal task requests, conversational automation creation, and
    # public live-information queries.
    if handoff_question is None:
        task_outcome = _resolve_task_outcome(query, q, confidence=confidence)
        if task_outcome is not None:
            return task_outcome
        automation_outcome = _resolve_automation_creation_intent(
            query, q, confidence=confidence,
        )
        if automation_outcome is not None:
            return automation_outcome
        if not private_resource:
            current_info_outcome = _resolve_public_current_info_outcome(
                query, q, confidence=confidence,
            )
            if current_info_outcome is not None:
                return current_info_outcome

    # Explicit general search retrieval options route any non-private query
    # to search.general when no other specialized capability matched.
    if (has_search_options or research_continuation) and not private_resource and not no_web_requested:
        route = CAPABILITY_ROUTES["search.general"]
        return CapabilityDecision(
            intent="search.general",
            confidence=max(confidence, 0.9),
            requires_tool=True,
            requires_live_data=bool(route.get("requires_live_data", False)),
            capability=route.get("required_capability"),
            preferred_plugin=route.get("preferred_plugin"),
            handler=route.get("handler"),
            requires_chat_capable_model=bool(route.get("allow_llm_only", False)),
            allow_llm_only=bool(route.get("allow_llm_only", False)),
            missing_requirements=(),
        )

    # Generic "set up" wording is a lower-priority plugin fallback.
    # Registered automation, timer, time, and weather intents win first.
    if plugin_request is not None:
        return _plugin_inspection_decision(plugin_request, confidence=confidence)

    # Detect broad conversational subtypes
    subtype = None
    if any(keyword in q for keyword in ["joke", "humor", "laugh", "funny", "comedy"]):
        subtype = "humor_request"
    elif any(keyword in q for keyword in ["fun fact", "trivia", "interesting fact"]):
        subtype = "trivia_request"

    return CapabilityDecision(
        intent="general.chat",
        subtype=subtype,
        confidence=confidence,
        requires_tool=False,
        requires_live_data=False,
        allow_llm_only=True,
        requires_chat_capable_model=True,
    )

# These are retrieval strategies within web.search. They do not grant a
# capability, select a provider, authorize inference, or change chat topology.
SEARCH_MODES = frozenset({
    "general", "news", "docs", "deep_research", "structured_extract",
    "weather", "stock_market",
})


def resolve_search_mode(query: str, requested_mode: Any = None) -> Optional[str]:
    """Resolve an explicit Search workspace request through CORTEX.

    The workspace itself supplies public-search intent. Automatic selection
    uses the existing capability decision and conservative retrieval hints.
    Ambiguous product-specific requests retain general search. Structured
    extraction requires explicit selection and its own extraction options.
    """
    q = " ".join(str(query or "").casefold().replace("’", "'").split())
    if _has_no_web_restriction(q):
        return None

    if requested_mode is not None:
        if not isinstance(requested_mode, str):
            return None
        normalized = requested_mode.strip().lower().replace("-", "_")
        if normalized != "auto":
            return normalized if normalized in SEARCH_MODES else None

    # A blank automatic draft must still reach the existing needs_query
    # clarification. Do not infer public lookup of a private resource.
    if not q:
        return "general"
    if _is_private_resource_query(q):
        return None

    decision = resolve_capability_decision(query, has_search_options=True)
    if decision.intent == "search.weather":
        return "weather"
    if decision.intent != "search.general":
        return None

    # Mode hints describe the requested retrieval product, not arbitrary
    # occurrences of words like "latest", "price", "deep" or "guide".
    # Specialized observations still take precedence above.
    if re.search(r"\b(?:deep|in[- ]depth)\s+research\b", q):
        return "deep_research"
    if re.search(r"\b(?:official\s+documentation|api\s+reference|release\s+notes|changelog)\b", q) or re.search(
        r"\bdocumentation\s+(?:for|of|on)\s+\S", q
    ):
        return "docs"
    if re.search(r"\b(?:stock\s+market\s+news|stock\s+market\s+headlines)\b", q):
        return "stock_market"
    if re.search(r"\b(?:latest|recent|breaking|current)\s+(?:news|headlines)\b", q) or re.search(
        r"\b(?:news|headlines)\s+(?:about|from|on|in|of|for)\s+\S", q
    ):
        return "news"
    return "general"
