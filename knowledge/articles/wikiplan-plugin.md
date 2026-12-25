---
categories:
- knowledge-sources
created: '2026-12-25T06:22:56.320239+00:00'
id: wikiplan-plugin
modified: '2026-12-25T06:37:22.867932+00:00'
tags:
- knowledge-sources
- wikiplan
- planning
- plugin
- ai
title: WikiPlan Plugin
type: leaf
---

# WikiPlan Plugin

[WikiPlan](https://github.com/inckie/WikiPlan) is the sister project of WikiKnowledge. A knowledge base says what is true now, and a plan says what should change. The WikiPlan Plugin connects a plan to a knowledge base, so that each can link to the other and agents can use both without mixing them up.

## Links in Both Directions

| From | To | Link |
| :--- | :--- | :--- |
| Article | Plan item | `[[src:plan/WP-12]]`, where `plan` is the name of the source |
| Plan item | Article | `[[article-id]]`, or `[[src:source-name/module]]` for source code |

A link to a plan item has a 📋 icon and shows the title of the item. Point at it to see the status. The item opens like an article, with its description, acceptance criteria, AI summary, children and dependencies. It is read-only. Change it in WikiPlan.

Files that are attached to a plan item are listed on its page, and `[[file:sketch.png]]` in its text shows the picture. The files stay in the `media` directory of the plan.

Below an article, **In the Plan** lists the items that mention it, unfinished ones first. Agents get the same list from `get_backlinks`.

> [!TIP]
> Before you change a module, call `get_backlinks` on its article. It shows which articles depend on it and what is already planned.

## Plans Stay Out of the Knowledge

Plan items are not in search, article lists, tags, categories or the [[embedding-search|semantic index]]. An agent that asks how something works must not get an answer about how it might work one day. Items that are not finished also say so at the top.

For the same reason, do not describe planned behavior in articles. Link to the plan item, and update the article when the work is done.

## Configuration

Declare the plan in `knowledge/sources.json`:

```json
{
  "sources": {
    "plan": {
      "type": "wikiplan",
      "default_path": "../.agents/plans",
      "url": "http://localhost:8100",
      "knowledge_bases": { "default": "self" }
    }
  }
}
```

| Field | Purpose |
| :--- | :--- |
| `default_path` | The plan directory, which contains `plan.yaml` and `items/`. As for every local source, `.settings/sources.json` can override it on one computer |
| `url` | Optional. Address of the WikiPlan web UI, for an "open in WikiPlan" link on each item |

WikiPlan does not have to be installed or running, because the plugin reads the text files of the plan. Changes to the plan appear without a rescan.

To open articles from the other side, set the WikiKnowledge address in the settings of WikiPlan.

## Maintenance

`kb_health` lists articles that only the plan mentions. Either they are still to be written, or they were renamed and the link in the plan is outdated.

The implementation is described in [[src:wikiknowledge/wikiplan-plugin-source|its source module]].