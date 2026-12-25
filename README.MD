# WikiKnowledge. Knowledge engineering for Humans and AIs.

![Logo](knowledge/media/wikiknowledge-logo.svg)


WikiKnowledge is designed to solve the problem of "fragmented" knowledge by building a hierarchical, fractal knowledge graph. Unlike Wikipedia, which can be difficult to follow as a structured educational path, WikiKnowledge uses "overview" articles (category articles) to provide summary-driven pathways through different layers of information. Combination of the hierarchical structure and wiki tools allows users and AIs to easily navigate through the knowledge graph, while also providing a clear overview of the relationships between different topics.

See [knowledge/categories/overview.md](knowledge/categories/overview.md) for the overview of the project.

What comes next is planned in [.agents/plans](.agents/plans/plan.yaml) with [WikiPlan](https://github.com/inckie/WikiPlan). The items are readable text files in [.agents/plans/items](.agents/plans/items). To see them in the browser, run this in a WikiPlan checkout: `uv run wikiplan serve /path/to/WikiKnowledge/.agents/plans`.
