---
categories:
- knowledge-driven-development
created: '2026-12-23T04:18:24.390551+00:00'
id: top-down-waves
modified: '2026-12-23T04:32:26.303368+00:00'
tags:
- methodology
- governance
- ai
- source-code
- best-practices
title: 'Top-Down Waves: How Laws Reach the Code'
type: leaf
---

# Top-Down Waves: How Laws Reach the Code

In a project governed by a [[project-constitution|constitution]], intent moves in one direction: from requirements and laws, through architecture, into code. A change at the top starts a **wave** that travels down one level at a time. As it does, the laws **project into** the code: each level restates them in more concrete terms, until they show up as module boundaries, names, and tests.

## The Wave

```mermaid
flowchart TD
    L["Requirement or law changes<br/>(human decision)"] --> A["Architecture wave<br/>Category overviews and architectural laws"]
    A --> C["Code wave<br/>Modules and their embedded articles"]
    C --> V["Verification<br/>Tests and checks"]
    V -. "conflict: report it, do not rewrite the law" .-> L
```

For example, suppose the requirement "the app must work offline" is added:

1. **Law.** A human adds the requirement to the knowledge base.
2. **Architecture.** An agent updates the overview: edits go to a local queue and are sent when the connection returns.
3. **Code.** The agent changes the affected modules and the articles embedded in them.
4. **Verification.** A test makes an edit without a connection and checks that it arrives later.

Finish each level before starting the next. Code written before the architecture is settled usually has to be written again.

## What a Projected Law Looks Like

| Level | How the law "the API uses only the storage interface" appears |
| :--- | :--- |
| Law | One sentence with its reason |
| Architecture | A storage layer drawn as a separate box with one entry point |
| Module article | "Route handlers call the storage abstraction", with a link to it |
| Code | An argument typed as `StorageBackend`, not as a concrete class |
| Test | A run against a minimal backend that has nothing beyond the interface |

By the last level the law no longer needs to be quoted. A reader who has never opened the wiki still follows it, because the code offers no other obvious way to work.

Project the **meaning** of a law, not its **text**. A law copied into twenty docblocks becomes twenty copies that go out of date. State it once and link to it:

```python
"""Order export.

:wk-id: order-export
:wk-tags: orders, export
:wk-categories: backend

Streams rows instead of loading them, as required by [[law-bounded-memory]].
"""
```

With the [[source-code-plugin|Source Code Plugin]] connected, that link also works in reverse. `get_backlinks("law-bounded-memory")` lists the modules that declare they depend on the law, which is the starting list for the next wave.

> [!NOTE]
> The plugin indexes one annotated documentation block per file. Links in ordinary comments, or in files without a `wk-id`, do not appear as backlinks. Treat the list as a starting point and search the code as well.

## Changes From Below Stay Below

The wave does not run in reverse. Refactoring a module, replacing an algorithm, or fixing a bug changes the code and its embedded article. As long as the module's contract stays the same, the architecture overviews and laws stay as they are.

This is why implementation details are kept out of the wiki. If they leaked upward, every refactoring would make the overviews wrong.

Sometimes the code shows that a law is wrong or impossible to satisfy. That is valuable information, but it is not permission to edit the law. The agent reports the conflict, a human decides, and any change starts a new wave from the top.

### Waves and Summary Updates

WikiKnowledge also has an update that travels upward: when an article changes, its parent categories become outdated and their AI summaries are [[category-features|refreshed]]. The two do not conflict, because they carry different things:

| | Top-down wave | Summary update |
| :--- | :--- | :--- |
| **Carries** | Decisions | Descriptions |
| **Direction** | Law to code | Article to parent category |
| **May change** | Architecture, code, tests | Only the AI blocks of categories |
| **Detected by** | A person or agent following backlinks | `get_category_status` |

WikiKnowledge does not start the top-down wave by itself. Changing a law does not mark the code below it as outdated, so whoever changes the law is responsible for running the wave.

## Running a Wave

1. Change the law or requirement, with human approval.
2. Call `get_backlinks` on it, and follow the results down through architecture articles to source articles.
3. Update the architecture articles that are affected.
4. Update the code in the smallest change that satisfies the new law, along with its embedded article.
5. Add or adjust the check that proves compliance. See [[verifying-design-goals|Verifying Design Goals With Evidence]].
6. Refresh outdated category summaries and run `kb_health` to find broken links.

## Related Articles

- [[ai-source-code-annotations|AI Source Code Annotations Guide]] covers the syntax for articles embedded in code.
- [[project-constitution|Project Constitution and Laws]] describes the tiers that a wave passes through.