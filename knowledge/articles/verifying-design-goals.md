---
categories:
- knowledge-driven-development
created: '2026-12-23T04:26:01.927639+00:00'
id: verifying-design-goals
modified: '2026-12-23T04:26:01.927659+00:00'
tags:
- methodology
- verification
- performance
- testing
- best-practices
title: Verifying Design Goals With Evidence
type: leaf
---

# Verifying Design Goals With Evidence

"The interface responds instantly" and "every frontend looks the same" are common design goals, and easy to lose. No single change breaks them. They wear away through many small changes, each of which looks harmless in review. An AI agent is especially likely to miss this, because it often cannot feel a delay or see the screen.

A goal in the [[project-constitution|constitution]] therefore needs a partner in the verification tier: a mechanism that turns the goal into evidence. Without one, the goal is only a wish.

## From Goal to Evidence

```mermaid
flowchart LR
    G["Goal<br/>'Feels instant'"] --> M["Observable<br/>Key press to screen update"]
    M --> C["Controlled capture<br/>Same device, same steps"]
    C --> R["Stored record<br/>Tied to a commit"]
    R --> J["Judgment<br/>Compare with the previous record"]
    J -. "regression" .-> F["Fix the code"]
    F --> C
```

For each goal in the constitution, name the law that verifies it, and link the two in both directions. A goal with no such link has no protection yet.

## Example: A TV App With Several Frontends

One TV application renders the same screens through separate frontends for different platforms, on top of a shared core. Two of its constitutional goals are a fast response on weak hardware and near-identical rendering on every platform. Each has its own verification law.

### Fast Response: Performance Snapshots

A script drives the real app through a fixed scenario: it switches content, presses navigation keys while data is still loading, and saves the timings to a file in the repository. The law makes the numbers trustworthy:

- **Measure on the hardware the goal is about.** A fast result on a developer's computer says nothing about a weak TV box.
- **Compare like with like.** Two snapshots are compared only if they share the platform, the build type, and the device.
- **Record how fast the machine is.** Each snapshot includes the result of a small fixed CPU benchmark, so nobody mistakes a faster device for faster code.
- **Commit the baseline first.** An optimization takes two commits: the measurement before the change, then the change together with the new measurement. The claimed improvement can be checked later.

### Identical Rendering: Visual Snapshots

One set of fixtures is rendered by every frontend, and the screenshots are placed side by side in a report:

- **One source of test data.** All frontends draw the same fixtures, so any difference comes from the rendering.
- **Two scales.** Isolated components show where a difference starts. Full screens show spacing and layering problems that components hide.
- **A fixed canvas.** Every capture has the same logical size, with debug controls hidden.
- **Classify before fixing.** A difference is either a real bug or a known limitation of a simulator, and limitations are documented.
- **Fix at the right level.** If the cause is in the shared core, it is fixed there once, not worked around in each frontend.

Checks like these find what code review does not, such as a gap that is slightly too large in only one frontend.

## Evidence, Rules, and Gates

Verification can have different strengths:

| Strength | What happens on a violation | Suits |
| :--- | :--- | :--- |
| **Rule** | Nothing, unless somebody notices | Decisions that cannot be measured |
| **Evidence** | A record shows it, and a person or agent has to judge it | Goals that need interpretation, such as visual similarity |
| **Gate** | A test fails and stops the change | Goals with a clear limit, such as a response time budget or a layer boundary |

The TV example works at the level of **evidence**. The scripts capture and organize, while the comparison is made by whoever reviews it, because the project's laws require it before a change is accepted. That is a good place to start: collecting evidence shows how much results vary, and so which limit would be realistic for a gate.

Turn evidence into a gate when the limit is clear and the measurement is stable. A gate that fails at random teaches everyone to ignore it.

## What This Gives AI Agents

- **A way to check their own work.** The agent can capture, compare, fix, and capture again without waiting for a human to look.
- **A definition of done.** "It should be faster now" is not a result. Two comparable snapshots are.
- **Protection against trading goals away.** An improvement to one goal that harms another shows up in the other goal's evidence.

## Setting It Up

1. Pick one goal from the constitution and decide what can be observed about it.
2. Write a script that captures it under fixed conditions, with one command.
3. Store small text records, such as JSON, in the repository together with the commit and environment. Keep large generated files, such as screenshots, out of it.
4. Write the verification law: when to capture, what may be compared, and what counts as a violation.
5. Link the goal and the law to each other.

## Related Articles

- [[project-constitution|Project Constitution and Laws]] describes the tiers and how to write a law.
- [[top-down-waves|Top-Down Waves]] ends each wave with verification.