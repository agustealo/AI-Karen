import { expect, it } from "vitest";
import { canAddTask, projectLibrary } from "@/components/automation/studioLibrary";
import { discoveryFixture } from "./studioDiscoveryFixture";

const task = { id: "research", name: "Research", primaryAgent: "local" };
const item = discoveryFixture.capabilities[0];

it("joins by native identity and retains authoring metadata", () => {
  const [entry] = projectLibrary([task], discoveryFixture);
  expect(entry).toMatchObject({ ...task, availability: "available" });
  expect(canAddTask(entry)).toBe(true);
});

it.each([{ supported: false }, { requires_approval: true }, { category: "logic" },
  { capability_id: "other.research" }, { supported: undefined }])("blocks %o", override => {
  const descriptor = { ...item, ...override } as typeof item;
  const [entry] = projectLibrary([task], { ...discoveryFixture, capabilities: [descriptor] });
  expect(canAddTask(entry)).toBe(false);
});

it("rejects a mismatched adapter or ambiguous identity", () => {
  expect(() => projectLibrary([task], { ...discoveryFixture, provider_id: "other" })).toThrow();
  expect(() => projectLibrary([task], { ...discoveryFixture, capabilities: [item, item] })).toThrow();
});
