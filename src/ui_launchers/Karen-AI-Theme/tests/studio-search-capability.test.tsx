import React from "react";
import { describe, expect, it, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import {
  JobWorkflowCanvas,
  capabilityConfigProblems,
  workflowIssues,
  type LibraryTask,
  type WorkflowTask,
} from "@/components/automation/JobWorkflowCanvas";
import { canAddTask, projectLibrary } from "@/components/automation/studioLibrary";

const SEARCH_INPUT_SCHEMA = {
  type: "object",
  additionalProperties: false,
  required: ["query"],
  properties: {
    query: {
      type: "string",
      title: "Search query",
      description: "What to search for on the live web.",
      minLength: 1,
      maxLength: 500,
    },
    mode: {
      type: "string",
      title: "Search mode",
      description: "Retrieval strategy to run.",
      enum: ["general", "news", "docs", "deep_research", "weather"],
      default: "news",
    },
    max_urls: {
      type: "integer",
      title: "Maximum sources",
      description: "Maximum number of source URLs to acquire (1-10).",
      minimum: 1,
      maximum: 10,
      default: 5,
    },
    time_range: {
      type: "string",
      title: "Time range",
      description: "Optional freshness window supported by the search provider.",
      enum: ["day", "week", "month", "year"],
    },
    allowed_domains: {
      type: "array",
      title: "Allowed domains",
      description: "Optional domains to restrict results to.",
      items: { type: "string" },
      maxItems: 20,
    },
  },
};

const SEARCH_OUTPUT_SCHEMA = {
  required: ["query", "mode", "status", "provider", "source_count", "degraded", "sources"],
  properties: {
    query: { type: "string" },
    mode: { type: "string" },
    status: { type: "string" },
    provider: { type: "string" },
    source_count: { type: "integer" },
    degraded: { type: "boolean" },
    sources: {
      type: "array",
      items: {
        type: "object",
        properties: {
          title: { type: "string" },
          url: { type: "string" },
        },
      },
    },
  },
};

describe("P4B Governed Web Search Studio projection and schema-driven inspector", () => {
  const savedTask: LibraryTask = {
    id: "briefing",
    name: "Briefing Synthesizer",
    primaryAgent: "research",
    description: "Summarize verified search sources.",
  };

  const discovery = {
    provider_id: "karen-jobs",
    capabilities: [
      {
        capability_id: "karen.task.briefing",
        category: "action",
        supported: true,
        requires_approval: false,
      },
      {
        capability_id: "karen.capability.search.intelligent",
        category: "action",
        supported: true,
        requires_approval: false,
        display_name: "Governed Web Search",
        description: "Run a governed live web or news search.",
        input_schema: SEARCH_INPUT_SCHEMA,
        output_schema: SEARCH_OUTPUT_SCHEMA,
      },
    ],
  };

  it("projects native search capability alongside saved tasks with schema contracts", () => {
    const library = projectLibrary([savedTask], discovery);
    expect(library).toHaveLength(2);
    const searchEntry = library.find(item => item.step_kind === "capability");
    expect(searchEntry).toBeDefined();
    expect(searchEntry?.capability_id).toBe("karen.capability.search.intelligent");
    expect(searchEntry?.availability).toBe("available");
    expect(searchEntry?.inputSchema).toEqual(SEARCH_INPUT_SCHEMA);
    expect(searchEntry?.verificationContract?.schema).toEqual(SEARCH_OUTPUT_SCHEMA);
    expect(canAddTask(searchEntry!)).toBe(true);

    const unavailableLibrary = projectLibrary([savedTask], {
      ...discovery,
      capabilities: [
        discovery.capabilities[0],
        { ...discovery.capabilities[1], supported: false },
      ],
    });
    const blockedSearch = unavailableLibrary.find(item => item.step_kind === "capability");
    expect(blockedSearch?.availability).toBe("unavailable");
    expect(canAddTask(blockedSearch!)).toBe(false);
  });

  it("validates required schema fields and weather filter conflicts", () => {
    const library = projectLibrary([savedTask], discovery);
    const searchDef = library.find(item => item.step_kind === "capability")!;

    const emptyStep: WorkflowTask = {
      id: "karen.capability.search.intelligent",
      name: "Governed Web Search",
      step_kind: "capability",
      capability_id: "karen.capability.search.intelligent",
      config: { mode: "news", max_urls: 5 },
    };
    expect(capabilityConfigProblems(emptyStep, searchDef)).toContain("Search query is required.");
    expect(workflowIssues([emptyStep], library, false)[0]).toContain("Search query is required.");

    const badWeather: WorkflowTask = {
      ...emptyStep,
      config: { query: "Kingston", mode: "weather", time_range: "day" },
    };
    expect(capabilityConfigProblems(badWeather, searchDef)).toContain(
      "Weather mode does not support time range or domain filters.",
    );

    const validStep: WorkflowTask = {
      ...emptyStep,
      config: { query: "Jamaica news", mode: "news", max_urls: 3, time_range: "day" },
    };
    expect(workflowIssues([validStep], library, false)).toEqual([null]);
  });

  it("renders schema-driven controls on add and exposes search outputs for downstream KAS-02 bindings", () => {
    const library = projectLibrary([savedTask], discovery);

    function Harness() {
      const [steps, setSteps] = React.useState<WorkflowTask[]>([]);
      return (
        <JobWorkflowCanvas
          tasks={steps}
          library={library}
          libraryState="ready"
          onChange={setSteps}
          onRetry={vi.fn()}
        />
      );
    }

    render(<Harness />);

    // Add Governed Web Search from the library
    fireEvent.click(screen.getByRole("button", { name: "Add Governed Web Search" }));

    // Schema-driven inspector controls render from input_schema
    const queryInput = screen.getByLabelText(/Search query/i) as HTMLInputElement;
    const modeSelect = screen.getByLabelText(/Search mode/i) as HTMLSelectElement;
    const maxUrlsInput = screen.getByLabelText(/Maximum sources/i) as HTMLInputElement;
    expect(modeSelect.value).toBe("news");
    expect(maxUrlsInput.value).toBe("5");

    // Required query validation alert shows until filled
    expect(screen.getAllByText(/Search query is required\./i).length).toBeGreaterThan(0);
    fireEvent.change(queryInput, { target: { value: "Jamaica news" } });
    fireEvent.change(maxUrlsInput, { target: { value: "3" } });
    expect(queryInput.value).toBe("Jamaica news");
    expect(maxUrlsInput.value).toBe("3");

    // Add downstream saved task and open KAS-02 input binding selector
    fireEvent.click(screen.getByRole("button", { name: "Add Briefing Synthesizer" }));
    fireEvent.click(screen.getByRole("button", { name: /Add input/i }));

    const stepSelect = screen.getByLabelText(/Bind from step/i);
    fireEvent.change(stepSelect, { target: { value: "0" } });

    const fieldSelect = screen.getByLabelText(/Step output/i);
    // Built-in sources + structured search output paths are selectable!
    expect(fieldSelect.innerHTML).toContain("Sources (list)");
    expect(fieldSelect.innerHTML).toContain("structured:provider");
    expect(fieldSelect.innerHTML).toContain("structured:sources.0.url");
  });

  it("preserves trailing commas and spaces while typing domain lists and rejects unsupported capability bindings", () => {
    const library = projectLibrary([savedTask], discovery);
    let latestSteps: WorkflowTask[] = [];

    function Harness() {
      const [steps, setSteps] = React.useState<WorkflowTask[]>([
        {
          id: "karen.capability.search.intelligent",
          name: "Governed Web Search",
          step_kind: "capability",
          capability_id: "karen.capability.search.intelligent",
          config: { query: "Jamaica news", mode: "news", max_urls: 5 },
        },
      ]);
      latestSteps = steps;
      return (
        <JobWorkflowCanvas
          tasks={steps}
          library={library}
          libraryState="ready"
          onChange={setSteps}
          onRetry={vi.fn()}
        />
      );
    }

    render(<Harness />);
    fireEvent.click(screen.getByRole("button", { name: /Step 1: Governed Web Search/i }));

    const domainsInput = screen.getByLabelText(/Allowed domains/i) as HTMLInputElement;
    // Typing trailing comma + space must stay intact while typing
    fireEvent.change(domainsInput, { target: { value: "example.com, " } });
    expect(domainsInput.value).toBe("example.com, ");
    expect(latestSteps[0].config?.allowed_domains).toEqual(["example.com"]);

    fireEvent.change(domainsInput, { target: { value: "example.com, news.example.org" } });
    expect(domainsInput.value).toBe("example.com, news.example.org");
    expect(latestSteps[0].config?.allowed_domains).toEqual(["example.com", "news.example.org"]);

    fireEvent.blur(domainsInput);
    expect(domainsInput.value).toBe("example.com, news.example.org");

    // Unconsumable binding on a capability step must surface an issue
    const badBindingStep: WorkflowTask = {
      id: "karen.capability.search.intelligent",
      name: "Governed Web Search",
      step_kind: "capability",
      capability_id: "karen.capability.search.intelligent",
      config: { query: "Jamaica news", mode: "news" },
      inputs: [{ name: "mode", type: "string", source: { step: 0, field: "answer" }, required: true }],
    };
    const issues = workflowIssues([savedTask, badBindingStep], library, false);
    expect(issues[1]).toContain('only a string input named "query" is supported');
  });
});
