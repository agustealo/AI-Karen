export const discoveryFixture = {
  provider_id: "karen-jobs",
  capabilities: ["research", "write", "t1", "t2", "check", "hold", "qualified", "one", "two", "review"].map(id => ({
    capability_id: "karen.task." + id, category: "action", supported: id !== "review", requires_approval: id === "review",
  })),
};
