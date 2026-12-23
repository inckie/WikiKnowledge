---
categories:
- knowledge-driven-development
created: '2026-12-23T04:18:24.388875+00:00'
id: project-constitution
modified: '2026-12-23T04:26:01.929303+00:00'
tags:
- methodology
- constitution
- governance
- ai
- best-practices
title: Project Constitution and Laws
type: leaf
---

# Project Constitution and Laws

A software project written largely by AI agents drifts. Each session starts without memory of the last one, sees only part of the code, and fixes the problem in front of it. Every local fix can look reasonable while the project as a whole loses its shape.

A **constitution** counters this. It is a short set of principles at the top of the knowledge base, with more specific laws derived from it. An agent reads the laws that apply before it changes code, so every session starts from the same decisions.

## The Four Tiers

```mermaid
flowchart TD
    T0["Tier 0: Constitution<br/>What must always be true"] --> T1["Tier 1: Architectural laws<br/>Structure that follows from it"]
    T0 --> T2["Tier 2: Implementation laws<br/>How code is written here"]
    T1 --> T3["Tier 3: Verification laws<br/>How compliance is proven"]
    T2 --> T3
    T1 --> C["Modules and platforms"]
    T2 --> C
```

| Tier | Question it answers | Example | Who changes it |
| :--- | :--- | :--- | :--- |
| **0. Constitution** | What must always be true? | "The interface feels instant on weak hardware" | A human, rarely |
| **1. Architectural laws** | What structure does that require? | "Rendering never waits for the network" | A human, or an agent with approval |
| **2. Implementation laws** | How do we write code here? | "Reuse an existing helper before adding a dependency" | A human, or an agent with approval |
| **3. Verification laws** | How do we prove it? | "Compare performance only between runs on the same device" | Updated along with the checks |

Each goal in the constitution needs a law in tier 3 that can show whether it still holds. [[verifying-design-goals|Verifying Design Goals With Evidence]] shows how to do this for goals such as speed and visual consistency.

A lower tier can make a higher one more specific, but it cannot contradict it. When two laws conflict, the higher tier wins.

## How Laws Keep Agents Focused

- **Smaller search space.** A law settles a question once. The agent does not reopen it in every session or invent a second answer.
- **A test for scope.** Work that serves no requirement or law is probably not needed.
- **A reason to stop.** If a task can only be done by breaking a law, the agent reports the conflict instead of working around it.
- **Little context.** A few short laws fit in the context window next to the task. A long flat wiki does not, and its implementation notes crowd out the goals.

## How Laws Keep the Project Consistent and Clean

- Modules written months apart, by different agents, follow the same structure because they derive from the same text.
- A review can point to a law instead of arguing about taste.
- Code that no longer serves any law or requirement is easy to identify and delete.
- An exception is visible, because it has to be written down or the law has to change.

## Writing a Law

Keep each law in its own leaf article so that it can be linked to, and collect the laws in one category. A useful law has:

1. **The rule**, in one or two sentences that can be judged true or false for a given change.
2. **The reason**, including the higher law it comes from. An agent needs the reason to handle cases the rule did not foresee.
3. **The scope**: which modules it covers, and any known exceptions.
4. **The check**: the test, tool, or review step that catches a violation.

Laws describe decisions, not code. Class names, signatures, and endpoints belong in [[ai-source-code-annotations|source code annotations]].

> [!TIP]
> Keep the constitution to a handful of principles. If everything is a law, agents can no longer tell which rules matter.

## Protecting the Laws

Put the text that only humans should change in a category article, inside a [[human-protected-blocks|human-protected block]]. Agents are instructed not to edit those blocks. This is a convention, not an access control, so changes to laws still deserve a review.

Knowledge bases do not load themselves into an agent's context. Name the laws category in the instructions the agent always reads, such as `AGENTS.md` or `CLAUDE.md`, and say that it comes first.

## Example: A Law in This Project

WikiKnowledge has an architectural law of this kind, stated in the [[src:wikiknowledge/storage-abstraction|Storage Abstraction Layer]]: the REST API, the MCP tools, and the index use only the `StorageBackend` interface.

- **Reason:** another storage backend can be added without changing the rest of the system.
- **Check:** `tests/test_storage_interface.py` runs the API and MCP tools on a minimal in-memory backend, and fails if code outside the storage package refers to a specific backend.

An agent that adds an endpoint does not have to rediscover this decision, and a shortcut around it fails the tests.

## Working With Domain-Driven Design

This approach works well with domain-driven design (DDD), because both put decisions about the domain above the code:

- **Ubiquitous language.** Laws are written in the terms of the domain. The same terms then appear in article titles, class names, and tests, so a law can be recognized in the code that follows it.
- **Bounded contexts.** Each context can have its own category with its own architectural laws, under one shared constitution. An agent working in one context reads the constitution and the laws of that context, not those of the whole system.
- **Domain rules.** Rules of the business are natural candidates for laws, because they stay true when the implementation changes.

DDD is not required. The tiers work the same way in a project without a rich domain model.

## Related Articles

- [[top-down-waves|Top-Down Waves: How Laws Reach the Code]] explains how a change to a law spreads.
- [[verifying-design-goals|Verifying Design Goals With Evidence]] explains how to enforce goals that are hard to test.
- [[knowledge-angles|One Knowledge Base, Many Angles]] explains how to keep laws easy to find for each reader.