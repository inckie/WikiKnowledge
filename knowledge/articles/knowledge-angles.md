---
categories:
- knowledge-driven-development
created: '2026-12-23T04:18:24.391774+00:00'
id: knowledge-angles
modified: '2026-12-23T04:26:01.932074+00:00'
tags:
- methodology
- category
- navigation
- best-practices
title: One Knowledge Base, Many Angles
type: leaf
---

# One Knowledge Base, Many Angles

The people and agents on a software project need different things from the same knowledge. Someone deciding what to build and an agent fixing a bug may both need to know about offline mode, but they ask different questions about it. Writing a separate document for each of them creates copies that soon disagree.

WikiKnowledge keeps each piece of knowledge in **one article** and offers several ways to reach it. Each way in is an **angle**, and categories are what create it.

## Who Reads the Knowledge Base

| Reader | Main question | Good entry point |
| :--- | :--- | :--- |
| Product owner | What does it do, and why? | Requirements and the [[project-constitution|constitution]] |
| Architect | How do the parts fit, and which rules hold them together? | Architecture overview and laws |
| Coding agent | What must I respect in this module? | The module's embedded article, then the laws it links to |
| Reviewer or tester | How do I know it is right? | Verification laws and their [[verifying-design-goals|evidence]] |
| New contributor | Where do I start? | The root overview |
| User or operator | How do I set it up and use it? | User manual |

## How Categories Create Angles

A folder gives a file one place. A category does not: an article can list several categories, and then it appears under each of them while its text exists once.

```mermaid
flowchart TD
    P["Product angle"] --> O["Offline mode"]
    A["Architecture angle"] --> O
    A --> Q["Sync queue module"]
    V["Verification angle"] --> O
    V --> Q
```

Three things make this more than filing:

- **Each category describes the article for its own reader.** The summary in a category article can stress what matters from that angle.
- **Categories form a hierarchy.** A reader starts at an overview, goes down only where needed, and can climb from any article to every angle it belongs to.
- **Code takes part.** A source file lists its categories in `wk-categories`, so a module can appear under a feature and under the architecture without a wiki page of its own. See the [[source-code-plugin|Source Code Plugin]].

For AI agents, the angle also saves context. An agent that opens the right category reads a page of summaries and then two or three articles, instead of the whole knowledge base.

## Example: An Article With Two Angles

The [[claude-plugin|Claude Code Plugin]] article belongs to two categories in this knowledge base:

- [[user-manual|User & AI Authoring Manual]] presents it as something to **install and configure**.
- [[system-architecture|System Architecture]] presents it as a **package with a design**, and compares it with the Antigravity plugin.

There is one article to maintain, and each reader meets it in terms that fit their question.

## Choosing Categories

Each angle should answer one question, such as "which part of the system is this?" or "which feature does it serve?". Then apply two rules:

1. **Within an angle, choose one place.** If an article fits two sibling categories of the same angle, the boundary between them is unclear, or the article covers two topics and should be split.
2. **Across angles, use as many as are useful.** Add a category when its readers would expect to find the article there, not only because the topic is related. For a related topic, a [[wiki-link-syntax|wiki link]] is enough.

In a project that uses domain-driven design, bounded contexts make a good angle: one category per context, with the terms of that context defined in its overview.

Other tools cover what categories do not:

| Need | Use |
| :--- | :--- |
| A group of readers needs its own entry point and summary | A category |
| A property that cuts across everything, such as `security` | A tag |
| One article depends on or explains another | A wiki link |
| The same passage has to be read in two places | A transclusion, `![[article-id#Section]]` |

## Keeping Angles Healthy

- When you add an article to a category, add it to that category's summary too. `get_category_status` reports members that are missing from the summary.
- Create a new angle when real readers keep asking a question that no category answers. An angle without readers is only upkeep.
- If two readers need contradictory statements, that is not a matter of angle. Either one statement is wrong, a [[project-constitution|law]] is missing, or the same word means different things in two parts of the domain and needs an article for each meaning.

## Related Articles

- [[category-features|Category Features]] describes how categories behave in the web UI.
- [[top-down-waves|Top-Down Waves]] describes how decisions move between the levels that these readers look at.