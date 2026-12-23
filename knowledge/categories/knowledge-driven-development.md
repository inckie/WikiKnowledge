---
categories:
- user-manual
created: '2026-12-23T04:18:24.392822+00:00'
id: knowledge-driven-development
modified: '2026-12-23T04:32:26.305496+00:00'
tags:
- methodology
- governance
- overview
title: Knowledge-Driven Development
type: category
---

<!-- human:start -->
WikiKnowledge can do more than describe a finished system. Used as the source of truth of a software project, it tells people and AI agents what the project must remain while its code keeps changing.

This category collects the principles for working that way. They apply to any project that keeps a WikiKnowledge base next to its code, and they work well together with domain-driven design.
<!-- human:end -->

## Articles in This Category

<!-- ai:start -->
The articles answer four questions: what governs the project, how that reaches the code, how to prove that it holds, and how each reader finds their part of it.

### [[project-constitution|Project Constitution and Laws]]
Organizes a project's rules into four tiers, from a short constitution down to verification laws. Explains how this keeps AI agents focused and the project consistent and clean, how to write and protect a law, and how the approach fits with domain-driven design.

### [[top-down-waves|Top-Down Waves: How Laws Reach the Code]]
Describes how a change to a law travels down through architecture into code and tests, and how laws project into the code along the way. Explains why refactoring stays isolated at the bottom, and gives the steps for running a wave with backlinks.

### [[verifying-design-goals|Verifying Design Goals With Evidence]]
Explains how to protect goals that erode gradually, such as fast response and identical rendering on every frontend. Uses performance snapshots and side-by-side visual comparison as examples, and distinguishes rules, evidence, and gates.

### [[knowledge-angles|One Knowledge Base, Many Angles]]
Shows how product owners, architects, coding agents, and other readers use the same articles from different angles. Covers how many-to-many categories create those angles, and how to choose between a category, a tag, a link, and a transclusion.
<!-- ai:end -->