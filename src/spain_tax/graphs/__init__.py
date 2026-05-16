"""LangGraph workflows.

All value streams in this project are LangGraphs (per
feedback_langgraph_for_value_streams in HiveMind):

  Runtime / ETL
    catalog_graph    — Tier 1: which actors to crawl, in what order
    channel_graph    — Tier 2: per-channel discover→fetch→parse coordination
    doc_graph        — Tier 3: per-document atomic ETL (fetch→parse→classify
                       →embed→write)
    auditor_graph    — cron: corpus closure + drift detection
    optimise_graph   — per-taxpayer optimisation walk

  Engineering
    engineering/graphs/scaffold_module.py — repo scaffold + bump workflow
    engineering/graphs/eval_run.py        — eval harness execution
    engineering/graphs/release_image.py   — bake + tag + publish container
"""
