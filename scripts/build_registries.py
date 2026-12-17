#!/usr/bin/env python3
# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Assemble the curated registry catalog shipped at boost_cli/data/registries.json.

Source data is the researched skill/rule/workflow registries. Each entry is
deduped by owner/repo, classified by type + category, and tagged with
`list_only` when the repo is an awesome-list that mostly links out (so its
scannable item count is far below its advertised total).

`est_items` for the 2026-07 batch is **measured**, not estimated: every repo's
file tree was walked and its skills/rules/workflows counted with the same rules
as `core.catalog.scan_dir`, so the number is a floor (items nested deeper than
the walk are missed) rather than a marketing figure. Rows predating that batch
keep their research estimates except where a re-measure disagreed.

Seven domains are curated end to end and are the useful `--category` values for
`boost tap --catalog`: `ai`, `architecture`, `ui`, `java`, `ecommerce`, `infra`,
`marketing`.
Their coverage floors are enforced by tests/unit/test_registry_categories.py.

Run:    python3 scripts/build_registries.py            # regenerate the JSON
Verify: python3 scripts/build_registries.py --check    # fail if it has drifted
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

DEST = Path(__file__).resolve().parent.parent / "boost_cli" / "data" / "registries.json"

# Repos that are index/awesome READMEs — they *point at* many items but ship
# few or no scannable item files themselves. Kept for discovery, flagged so
# count math stays honest.
LIST_ONLY = {
    "travisvn/awesome-claude-skills", "karanb192/awesome-claude-skills",
    "ComposioHQ/awesome-claude-skills", "Chat2AnyLLM/awesome-claude-skills",
    "GetBindu/awesome-claude-code-and-skills", "BehiSecc/awesome-claude-skills",
    "JayZeeDesign/awesome-claude-skills", "VoltAgent/awesome-agent-skills",
    "VoltAgent/awesome-openclaw-skills", "majiayu000/claude-skill-registry",
    "gmh5225/awesome-skills", "heilcheng/awesome-agent-skills",
    "sickn33/agentic-awesome-skills", "yusufkaraaslan/Skill_Seekers",
    "hesreallyhim/awesome-claude-code", "hesreallyhim/a-list-of-claude-code-agents",
    "subinium/awesome-claude-code", "jqueryscript/awesome-claude-code",
    "rahulvrane/awesome-claude-agents", "detailobsessed/awesome-devin",
    "hao-ji-xing/awesome-cursor", "johnlindquist/get-rules",
    "langgptai/awesome-claude-prompts",
    # READMEs of links: measure_registry.py finds 0 items in either (2026-10-16)
    "abubakarsiddik31/claude-skills-collection",
    "obviousworks/Claude-AI-skills-collection-2026",
}

# Repos that were curated here and have since been deleted or made private.
# They are recorded rather than merely deleted because the catalogue is
# assembled from research batches: a batch written before the repo vanished
# still names it, so dropping the row alone lets the next sweep re-add it from
# the same stale source. Verified with `--verify-live`, which is the runnable
# form of CLAUDE.md's "verify a repo is real before adding it" — a convention
# that six dead rows proved does not enforce itself.
#
# Archived-but-reachable repos are deliberately NOT here. They still clone and
# still ship their items; frozen is not gone.
RETIRED = {
    "MikroJit-Technologies/claude-skills":
        "404 since 2026-08 — the tap that broke `boost update` for every "
        "other tap on the maintainer's machine (see roadmap "
        "one-dead-tap-broke-every-update)",
    "pcliangx/AppGenesisForge":
        "404 since 2026-08 — clone prompts for credentials, which is what "
        "fails the scheduled eval-scale gate on its pinned corpus",
    "GDvega/super-android-kotlin-firebase-skill": "404 on 2026-10-16",
    "klovaaxel/web-a11y-agent-skills": "404 on 2026-10-16",
    "besoeasy/open-skills": "404 on 2026-10-16",
    "SchneiderSam/awesome-windsurfrules":
        "404 on 2026-11-15 — failed the scheduled eval-scale materialise "
        "(job 132842655538, exit 75)",
    "loulanyue/awesome-claude-notes":
        "404 on 2026-09-15 (eval-scale job 104378192858); its row went in "
        "8712e1e0 without this record",
}

# Rows moved to the name GitHub now redirects to, and the names they had. A
# machine that tapped a row under its old name holds the same repository, and
# `boost tap --catalog` deduped by name, so it cloned that repository a second
# time. Shipped as `formerly` on the row; `core.registry` reads it to treat a
# tap of a former name as this row. Only renames made after boost shipped a
# row belong here, and a former name must never be a row of its own.
FORMERLY = {
    "sickn33/agentic-awesome-skills": ("sickn33/antigravity-awesome-skills",),
    "detailobsessed/awesome-devin": ("ichoosetoaccept/awesome-windsurf",),
    "cheaper-inference/OmniRoute": ("diegosouzapw/OmniRoute",),
    "leogallego/ai-skills-ansible": ("leogallego/claude-ansible-skills",),
    "fmind/mlops-coding-skills": ("MLOps-Courses/mlops-coding-skills",),
    # Moved by the 2026-10-16 sweep without a `formerly`, so a tap made under
    # the old name read as no category and `tap --catalog` cloned it again.
    # v1.2.197 shipped every old name below, and each answered 301 to the new
    # one on 2026-11-07.
    "cursor/community-plugins": ("pontusab/directories",),
    "holtwood/awesome-cursorrules-zh": ("LessUp/awesome-cursorrules-zh",),
    "appeeky/aso-skills": ("Eronred/aso-skills",),
    "AIPentest/CyberStrikeAI": ("Ed1s0nZ/CyberStrikeAI",),
    "DVC2/cursor-agent-configs": ("DVC2/cursor_prompts",),
    "coreweave/forge-agent-lens-for-claude-code": ("wandb/weave-claude-code",),
    "jeremylongshore/tons-of-skills-marketplace":
        ("jeremylongshore/claude-code-plugins-plus-skills",),
    "davepoon/buildwithclaude": ("davepoon/claude-code-subagents-collection",),
}

# Rows whose repository GitHub reports `archived: true`. They still clone and
# still ship their items, so they stay rows (RETIRED is for the gone), but
# nothing upstream will fix them again. Shipped as `archived: true` on the row,
# only where set, so `boost tap --catalog --dry-run`, quickstart, `info` and
# `discover` can say so beside the name. The value is the note a re-check
# needs; every one was archived on GitHub on 2026-11-07.
ARCHIVED = {
    "wshobson/commands":
        "README: archived, new work happens in wshobson/agents, which "
        "already ships all 15 of its command names",
    "obra/superpowers-skills":
        "the superpowers plugin clones it; 10 of its 31 names are also "
        "skills obra/superpowers ships",
    "steipete/agent-rules":
        "README: old rules from mid 2025, new work is steipete/agent-scripts",
    "brennercruvinel/CCPlugins": "README: v1 remains stable and functional",
    "iannuttall/claude-agents": "no successor named",
    "DVC2/cursor-agent-configs": "README: the configs still work",
}

# Repos that ship their own installer and cannot be installed by copying
# Markdown. boost's install is "copy the item's directory into the canonical
# store and symlink it out"; for these the item is a thin entry point over a
# build step boost does not run — `garrytan/gstack`'s `./setup` renders a
# per-host variant from ten TypeScript configs and its `/browse` and `/qa`
# skills drive a real Chromium behind Bun. Copying the Markdown alone produces
# a skill that *looks* installed and cannot run, which is the failure mode
# `store.source_dir_for` and `gitutil.materialize` exist to prevent and that
# materializing cannot fix here: the missing step is `bun install`, not a
# fetch. So the catalogue carries the repo (it is real, and worth searching)
# and the value is the upstream command to run instead. boost does not own
# bun, Chromium, or someone else's upgrade channel.
SELF_INSTALLING = {
    "garrytan/gstack":
        "git clone --single-branch --depth 1 "
        "https://github.com/garrytan/gstack.git ~/.claude/skills/gstack "
        "&& cd ~/.claude/skills/gstack && ./setup",
}

# The registries that earn the ★. Every row used to carry `curated: true`, so
# the star marked all 541 and said nothing; it now marks the most popular and
# most capable, which is what a newcomer reads it as. The rule, measured against
# GitHub on 2026-10-14: >= 10k stars, >= 5 items, not list-only, not archived,
# not self-installing — minus repos whose stars belong to a product rather than
# the skills it ships (an SDK, a gateway, a cookbook) — plus every default tap,
# so `tap --defaults` and `tap --catalog` agree about the same repo. Hardcoded
# because the build is offline and `--check` must be byte-for-byte; re-measure
# with `--verify-live`'s token and edit this set, never the JSON.
CURATED = frozenset({
    # default taps (config.DEFAULT_TAPS) that are in the catalogue
    "anthropics/skills", "obra/superpowers", "trailofbits/skills",
    "PatrickJS/awesome-cursorrules", "qdhenry/Claude-Command-Suite",
    "expo/skills", "K-Dense-AI/scientific-agent-skills",
    # official vendor registries
    "anthropics/claude-plugins-official",
    "anthropics/financial-services", "anthropics/knowledge-work-plugins",
    "microsoft/playwright", "openai/skills",
    "google/skills", "github/awesome-copilot", "vercel-labs/agent-skills",
    "huggingface/skills", "greensock/gsap-skills",
    # community, by stars
    "mattpocock/skills", "affaan-m/ECC", "DietrichGebert/ponytail",
    "nextlevelbuilder/ui-ux-pro-max-skill", "JuliusBrussee/caveman",
    "addyosmani/agent-skills", "pbakaus/impeccable",
    "coreyhaines31/marketingskills", "zhaoxuya520/reverse-skill",
    "wshobson/agents", "Yeachan-Heo/oh-my-claudecode",
    "mukul975/Anthropic-Cybersecurity-Skills", "davila7/claude-code-templates",
    "alirezarezvani/claude-skills", "OthmanAdi/planning-with-files",
    "phuryn/pm-skills", "Donchitos/Claude-Code-Game-Studios",
    "VoltAgent/awesome-claude-code-subagents",
    "EveryInc/compound-engineering-plugin", "AgriciDaniel/claude-seo",
    "muratcankoylan/Agent-Skills-for-Context-Engineering",
    "wanshuiyin/Auto-claude-code-research-in-sleep",
    "Orchestra-Research/AI-Research-SKILLs", "jeffallan/claude-skills",
    "zubair-trabzada/geo-seo-claude",
    # Removed 2026-11-07, re-measured against this rule. Not
    # anthropics/claude-code (154,910 stars): they belong to the product, and
    # the repo ships 3 commands, two of which (dedupe, triage-issue) triage
    # its own issue tracker through its scripts/gh.sh. Not
    # Leonxlnx/taste-skill (111,665): it ships 1 item, under the rule's 5. Not
    # composio-community/awesome-codex-skills (17,243): 832 of its 880 items
    # are `<app>-automation` templates that require Composio's `rube` MCP
    # server, so its stars belong to that product.
    # 2026-11 sweep, stars measured 2026-11-07. Not googleworkspace/cli: its
    # 32k stars belong to the `gws` binary, not the skills. Not
    # Imbad0202/academic-research-skills (55k): 13 of its 26 items are /ars-*
    # commands that stop when ${CLAUDE_PLUGIN_ROOT} does not resolve, and a
    # command boost installs is a loose file, so it never does.
    "emilkowalski/skills",
    "kepano/obsidian-skills", "SuperClaude-Org/SuperClaude_Framework",
    "cursor/plugins", "jakubkrehel/skills", "android/skills",
    # 167,121 stars on 2026-11-07, 284 items: catalogued once the scanner
    # read a persona's `color` (catalog.WORKFLOW_META_KEYS).
    "msitarzewski/agency-agents",
    # 2026-11-08 sweep, stars as that sweep's GET /repos read them. Not
    # shanraisshan/claude-code-best-practice (68,788): they belong to the
    # README guide, and 20 of its 43 items maintain the repo itself. Not
    # heygen-com/hyperframes (80,666), ruvnet/ruflo (81,198),
    # vercel-labs/agent-browser (46,984) or larksuite/cli (18,012): they
    # belong to the framework, platform or CLI the skills drive, as
    # googleworkspace/cli's do: each is a tool people run without its skills,
    # which are one surface among several. Not anthropics/claude-for-legal:
    # 9,931, under the bar. Yeachan-Heo/oh-my-codex (33,737) is starred
    # although 18 of its 29 skills call its `omx` CLI, because that CLI is
    # the other way round: its README sells OMX as "better prompts,
    # workflows, and runtime help", and the team, hud, state and question
    # subcommands are that help for the repo's own workflows. So the stars
    # are for the pack, as they are for its starred sibling oh-my-claudecode.
    "Yuan1z0825/nature-skills", "MiniMax-AI/skills", "Yeachan-Heo/oh-my-codex",
    "tanweai/pua", "AgriciDaniel/claude-obsidian", "ibelick/ui-skills",
})

# --- skills (SKILL.md registries) -------------------------------------------
SKILLS = [
    ("travisvn/awesome-claude-skills", "meta", "Curated awesome-list of Claude Skills, tools, and resources", 60, "high"),
    ("karanb192/awesome-claude-skills", "meta", "Curated list of 50+ verified Claude skills for Code/API/claude.ai", 50, "high"),
    ("ComposioHQ/awesome-claude-skills", "meta", "Curated Claude skills list plus Composio workflow integrations", 40, "high"),
    ("Chat2AnyLLM/awesome-claude-skills", "meta", "Metadata catalog of Claude Code skill source repos via GitHub API", 50, "med"),
    ("BehiSecc/awesome-claude-skills", "meta", "Curated list of Claude Skills", 40, "med"),
    ("JayZeeDesign/awesome-claude-skills", "meta", "Curated awesome-list of Claude skills", 16, "low"),
    ("VoltAgent/awesome-agent-skills", "meta", "1000+ agent skills index from official teams and community", 1000, "high"),
    ("VoltAgent/awesome-openclaw-skills", "meta", "Large aggregated index of OpenClaw/agent skills", 500, "low"),
    ("majiayu000/claude-skill-registry", "meta", "Searchable index of Claude Code skills aggregated from GitHub", 500, "high"),
    ("tech-leads-club/agent-skills", "meta", "Security-validated (Snyk-scanned) skill registry for coding agents", 84, "high"),
    ("gmh5225/awesome-skills", "meta", "Curated agent skills for Claude Code, Codex, Gemini CLI, Copilot", 8, "med"),
    ("heilcheng/awesome-agent-skills", "meta", "Tutorials, guides, and agent skills directories", 40, "med"),
    ("abubakarsiddik31/claude-skills-collection", "general", "Curated collection of official and community-built Claude skills", 40, "med"),
    ("obviousworks/Claude-AI-skills-collection-2026", "general", "Curated collection of official and community Claude skills", 30, "low"),
    ("sickn33/agentic-awesome-skills", "meta", "Aggregated agent skills for Claude Code, Codex, Cursor and Gemini CLI, some adapted from upstream repos; formerly sickn33/antigravity-awesome-skills (2947 skills)", 2947, "low"),
    ("alirezarezvani/claude-skills", "general", "Skills and agents across engineering, marketing, C-level and compliance domains (457 skills, 297 workflows)", 754, "high"),
    ("jeffallan/claude-skills", "web-dev", "Full-stack developer skills and workflow commands (67 skills, 10 workflows)", 77, "high"),
    ("oaustegard/claude-skills", "general", "Personal collection of Claude skills (codebases, data, media, GitHub)", 50, "high"),
    ("veniceai/skills", "data", "23 skills for the Venice.ai API surface areas", 21, "high"),
    ("LambdaTest/agent-skills", "devops", "60+ test-automation skills across Selenium, Playwright, Appium", 72, "high"),
    ("Orchestra-Research/AI-Research-SKILLs", "ai", "98 skills across 23 categories for the AI research lifecycle: quantization, fine-tuning with TRL and LLaMA-Factory, DeepSpeed, DSPy", 98, "high"),
    ("rampstackco/claude-skills", "web-dev", "103 skills covering full website lifecycle (brand, SEO, dev, ops)", 119, "high"),
    ("vercel-labs/agent-skills", "web-dev", "Vercel official skills: React/Next/RN best practices, deploy, design", 9, "high"),
    ("angular/skills", "web-dev", "Official Angular skills (angular-developer, angular-new-app)", 2, "high"),
    ("huggingface/skills", "ai", "Hugging Face ecosystem skills: Hub, LLM and vision training with TRL, local models, SageMaker deployment, Gradio and Spaces (26 skills)", 26, "high"),
    ("microsoft/skills", "infra", "Azure and Foundry SDK skills across Python, TS, .NET, Java, Rust, plus Azure Kubernetes Service operations (209 skills, 28 workflows)", 237, "high"),
    ("antfu/skills", "web-dev", "17 skills for the Vue/Vite ecosystem (nuxt, pinia, vitest, unocss)", 17, "high"),
    ("mattpocock/skills", "general", "Engineering and productivity skills: TDD, code review, grill-me, handoff, spec and tickets, writing for agents (39 skills, 1 workflow)", 40, "high"),
    ("addyosmani/agent-skills", "general", "Lifecycle skills and commands across spec, plan, build, test, review and ship (25 skills, 13 workflows)", 38, "high"),
    ("daymade/claude-code-skills", "general", "70+ skill marketplace (docs, GitHub, audio/video, finance, testing)", 70, "high"),
    ("mhattingpete/claude-skills-marketplace", "security", "Skills for forensics, metadata, git, test-fixing, review", 8, "med"),
    ("sanjay3290/ai-skills", "general", "Skills incl. deep-research, postgres, google-workspace, imagen", 8, "med"),
    ("NeoLabHQ/context-engineering-kit", "meta", "Skills: prompt-engineering, software-architecture, subagent-driven-dev", 6, "med"),
    ("coreyhaines31/marketingskills", "marketing", "CRO, copywriting, cold email, SEO, analytics and growth-engineering skills", 50, "high"),
    # `efficiency`: items that exist to make an agent emit less. Filed by item
    # name, not README — both of these read like general coding advice up top.
    # Focus strings describe what the items do and deliberately omit the
    # headline savings: independent paired benchmarks reproduced roughly a
    # fifth of each (ponytail -10.3% cost vs -20% advertised; caveman -8.5%
    # output tokens vs -65%), so quoting the advertised figure would make the
    # catalog a megaphone for a number its own source contradicts.
    ("DietrichGebert/ponytail", "efficiency", "Lazy-senior-dev rule + audit/debt/gain/review skills that cut code written (6 skills, 1 rule)", 7, "high"),
    ("JuliusBrussee/caveman", "efficiency", "Output-compression skill with intensity levels, commit/review/compress commands, and lean-build, safe-refactor and verify-and-stop skills (23 skills, 12 workflows)", 35, "high"),
    ("obra/superpowers-skills", "meta", "Community-editable companion skills repo to Superpowers (31 skills)", 31, "med"),
    ("obra/superpowers-lab", "general", "Experimental/evolving Superpowers skills", 15, "med"),
    ("conorluddy/ios-simulator-skill", "web-dev", "Single skill for driving the iOS Simulator", 1, "med"),
    ("lackeyjb/playwright-skill", "devops", "Single model-invoked Playwright browser-automation skill", 1, "med"),
    ("chrisvoncsefalvay/claude-d3js-skill", "data", "Single skill for producing D3.js charts", 1, "med"),
    ("jthack/ffuf_claude_skill", "security", "Single skill wrapping ffuf web fuzzing", 1, "med"),
    ("yusufkaraaslan/Skill_Seekers", "meta", "Tool that converts documentation sites into Claude skills", 5, "med"),
    # Listed in LIST_ONLY since the first batch but never given a row: it ships
    # no scannable item of its own, so est_items is its distinct outbound repo
    # links (267, counted from the README) rather than a file count.
    ("GetBindu/awesome-claude-code-and-skills", "meta", "Awesome-list index of Claude Code skills, plugins and tools (267 repos linked)", 267, "med"),
    # --- RAG / retrieval / vector-search skills (curated 2026-07) ------------
    ("weaviate/agent-skills", "rag", "Official Weaviate skills: agentic RAG, hybrid/semantic search, multimodal PDF, cookbooks", 12, "high"),
    ("pinecone-io/skills", "rag", "Pinecone's official Agent Skills library for building RAG pipelines", 10, "high"),
    ("pinecone-io/pinecone-claude-code-plugin", "rag", "Official Pinecone Claude Code plugin: chunk, embed, retrieve, cite", 6, "high"),
    ("saskinosie/weaviate-claude-skills", "rag", "Connect Claude to local Weaviate: manage collections, ingest, query with RAG", 5, "high"),
    ("OmidZamani/dspy-skills", "rag", "DSPy framework skills for programmatic prompting and RAG optimization", 15, "high"),
    ("osovv/grace-marketplace", "rag", "GRACE: Graph-RAG Anchored Code Engineering agent skill marketplace", 12, "high"),
    ("TakaGoto/rag-learning-academy", "rag", "Multi-agent Claude Code environment for mastering RAG end-to-end", 5, "med"),
    # --- 2026-07 batch: AI, architecture, UI, Java, eCommerce, infra ---
    # ai (49 repos, 807 measured items)
    ("lebsral/DSPy-Programming-not-prompting-LMs-skills", "ai", "AI skills for Claude Code, Cursor, and other coding agents. Build... (95 skills, 1 workflows)", 96, "med"),
    ("air-gapped/skills", "ai", "Claude Code plugin marketplace - 58 installable reference skills... (66 skills)", 66, "med"),
    ("po4yka/llm-wiki-skills", "ai", "Portable Agent Skills for building, operating, evaluating, and... (49 skills, 4 workflows)", 53, "med"),
    ("openai/skills", "ai", "Skills Catalog for Codex (44 skills)", 44, "high"),
    ("Goodnight77/rag-skills", "ai", "A collection of best-practice guides and skill definitions for... (39 skills)", 39, "med"),
    ("elastic/agent-skills", "ai", "Official Elastic Skills (35 skills)", 35, "high"),
    ("litestar-org/litestar-skills", "ai", "Opinionated first-party agent skills, plugins, subagents, slash... (30 skills, 3 workflows)", 33, "high"),
    ("anthropics/claude-plugins-community", "ai", "Community plugin marketplace for Claude Cowork and Claude Code... (30 skills)", 30, "high"),
    ("timwukp/MLOps-agent-skills", "ai", "A comprehensive collection of 25 Agent Skills for MLOps and LLMOps... (28 skills)", 28, "med"),
    ("hsliuustc0106/vllm-omni-skills", "ai", "a collection of skills for vllm-omni (24 skills)", 24, "high"),
    ("deepak-karkala/production-mlops-skills", "ai", "End-to-end MLOps workflows for teams running ML in production - from... (11 skills, 11 workflows)", 22, "med"),
    ("qdrant/skills", "ai", "Agent skills for Qdrant vector search: scaling, performance... (22 skills)", 22, "high"),
    ("langchain-ai/langchain-skills", "ai", "21 skills", 21, "high"),
    ("langchain-ai/skills-benchmarks", "ai", "21 skills", 21, "high"),
    ("anthropics/claude-tag-plugins", "ai", "19 skills, 1 workflows", 20, "high"),
    ("langwatch/skills", "ai", "LangWatch Skills - reusable capabilities for AI agents. Install with... (19 skills)", 19, "high"),
    ("anthropics/skills", "general", "Anthropic's example skills: docx, pdf, pptx and xlsx documents, canvas design and algorithmic art, brand guidelines and themes, plus claude-api, mcp-builder and skill-creator (20 skills)", 20, "high"),
    ("cobusgreyling/agent-skills", "ai", "Personal collection of Agent Skills for AI coding agents (Claude Code... (18 skills)", 18, "med"),
    ("param087/agent-ml-skills", "ai", "Production-grade Machine Learning, Data Science & MLOps skills for AI... (15 skills)", 15, "med"),
    ("datarobot-oss/datarobot-agent-skills", "ai", "Bring DataRobot platform capabilities to your coding agents (14 skills)", 14, "med"),
    ("togethercomputer/skills", "ai", "Skills to help your coding agents use Together AI products (14 skills)", 14, "high"),
    ("Arize-ai/arize-skills", "ai", "Agent skills for Arize - datasets, experiments, and traces via the ax CLI (13 skills)", 13, "high"),
    ("shen-shanshan/vllm-dev-skills", "ai", "A curated collection of Claude Code agent skills that accelerate the... (12 skills)", 12, "med"),
    ("mlflow/skills", "ai", "11 skills", 11, "high"),
    ("pydantic/skills", "ai", "6 skills, 4 workflows", 10, "high"),
    ("itsmostafa/llm-engineering-skills", "ai", "LLM Engineering Claude Skills (9 skills)", 9, "med"),
    ("mongodb/agent-skills", "ai", "Use the official MongoDB Skills with your favorite coding agent to... (8 skills)", 8, "high"),
    ("redis/agent-skills", "ai", "Redis' official collection of agent skills (8 skills)", 8, "high"),
    ("doggy8088/litellm-skills", "ai", "LiteLLM Agent Skills SDK Proxy GatewayRoutingCost... (7 skills)", 7, "med"),
    ("langchain-ai/deepagentsjs", "ai", "The batteries included agent harness (7 skills)", 7, "high"),
    ("lhbsaa/embedded-dev-skill", "ai", "Embedded Development Skill for Pi Coding Agent & OpenCode - ESP32... (7 skills)", 7, "low"),
    ("fmind/mlops-coding-skills", "ai", "Agent skills based on the MLOps Coding Course (7 skills)", 7, "med"),
    ("redis/agent-filesystem", "ai", "7 skills", 7, "high"),
    ("replicate/skills", "ai", "A collection of Agent Skills for building AI-powered apps with Replicate (7 skills)", 7, "high"),
    ("cohere-ai/vllm-skills", "ai", "5 skills, 1 rules", 6, "high"),
    ("iktakahiro/python-fastapi-ddd-skill", "ai", "A practical template for Building AI Agent Skills with Python... (6 skills)", 6, "low"),
    ("crewAIInc/skills", "ai", "5 skills", 5, "high"),
    ("togethercomputer/together-storage-claude-skills", "ai", "Claude Code skills for deploying & verifying Together T4 + CS3 over... (4 skills)", 4, "med"),
    ("run-llama/benchmark-claude-pdfs", "ai", "Benchmarks for Claude Code with and without the LiteParse skill, to... (3 skills)", 3, "med"),
    ("run-llama/llamaparse-agent-skills", "ai", "LlamaParse Agent Skills (3 skills)", 3, "med"),
    ("coreweave/forge-agent-lens-for-claude-code", "ai", "Claude Code plugin that traces sessions, tool calls, and subagents to... (3 skills)", 3, "med"),
    ("anthropics/launch-your-agent", "ai", "Claude Code skills that take a founder from idea to a live Claude... (2 skills)", 2, "med"),
    ("Arize-ai/claude-code-otlp-collector", "ai", "OTLP bridge that forwards Claude Code telemetry to Arize (2 skills)", 2, "med"),
    ("comet-ml/opik-skills", "ai", "Agent skills for integrating and instrumenting Opik: LLM observability... (2 skills)", 2, "med"),
    ("langfuse/skills", "ai", "Agent Skills for Langfuse, the open source LLM engineering platform... (2 skills)", 2, "med"),
    ("anthropics/code-migration-kit-with-claude-code", "ai", "Prompts, templates, and scripts for running large-scale language... (1 skills)", 1, "med"),
    ("run-llama/llama-agents", "ai", "Llama Agents + Workflows are an event-driven, async-first, step-based... (1 skills)", 1, "med"),
    ("wandb/skills", "ai", "Official Agent Skills for Weights & Biases Models and Weave (1 skills)", 1, "med"),
    ("wandb/weave-integration-skills", "ai", "AI coding agent skills for integration Weave to exist project (1 skills)", 1, "med"),
    # architecture (12 repos, 279 measured items)
    ("FullFran/Agent-skills-POC", "architecture", "Built to upskill my team on agentic AI - framework-agnostic Agent... (28 skills, 16 workflows)", 44, "med"),
    ("45ck/software-architecture-skills", "architecture", "Software architecture skill pack for architecture views, tradeoffs... (42 skills)", 42, "med"),
    ("l-gevity/l-gevity-skills", "architecture", "The L-GEVITY Software Architecture AI Skills (38 skills)", 38, "med"),
    ("areebahmeddd/test-k8s", "architecture", "Kubernetes and CNCF ecosystem (24 skills, 9 rules, 2 workflows)", 35, "med"),
    ("ronnythedev/dotnet-clean-architecture-skills", "architecture", "27 AI-ready skills for generating production-grade .NET code - Clean... (29 skills)", 29, "high"),
    ("proyecto26/system-design-skills", "architecture", "A divide-and-conquer wiki of system-design skills for Claude Code... (22 skills, 2 workflows)", 24, "med"),
    ("full-stack-skills/ddd-skills", "architecture", "Domain-Driven Design skills - COLA, microservices, hexagonal, clean (21 skills)", 21, "med"),
    ("ericgandrade/claude-superskills", "architecture", "18 Universal AI Skills for Claude Code, GitHub Copilot & 6 more... (18 skills, 1 rules)", 19, "high"),
    ("ForceInjection/domain-driven-design-skills", "architecture", "Domain driven design skills for architect (9 skills)", 9, "med"),
    ("keez97/claude-architecture-skills", "architecture", "7 Claude Code skills for software architecture review (Python, web... (7 skills)", 7, "low"),
    ("renyangY/y-ddd-skills", "architecture", "DDD DDD DDD (6 skills)", 6, "low"),
    ("joeyave/golang-ddd-skills", "architecture", "5 skills", 5, "low"),
    # ui (52 repos, 1498 measured items)
    ("MengTo/Skills", "ui", "Agent skills for designers and builders using Codex, Claude, Cursor... (118 skills)", 118, "high"),
    ("full-stack-skills/t2ui-skills", "ui", "T2UI component skills - 97 TUI components for Pencil MCP (97 skills)", 97, "med"),
    ("ihlamury/design-skills", "ui", "Opinionated UI constraints extracted from the best design systems. Use... (87 skills)", 87, "high"),
    ("syncfusion/maui-ui-components-skills", "ui", "Skills for Syncfusion .NET MAUI components. Enable AI-assisted... (77 skills)", 77, "high"),
    ("ancoleman/ai-design-components", "ui", "Comprehensive UI/UX and Backend component design skills for... (76 skills)", 76, "med"),
    ("BuilderIO/agent-native", "ui", "A framework for building agent-native applications (70 skills, 3 workflows)", 73, "high"),
    ("TheGoat395/Codex-Skills", "ui", "Codex-first Agent Skills library for premium frontend, website... (70 skills, 1 rules)", 71, "high"),
    ("urmzd/dotfiles", "ui", "Cross-platform dotfiles managed by Chezmoi with Homebrew/apt and... (50 skills, 8 workflows)", 58, "med"),
    ("rebyteai-template/rebyte-skills", "ui", "Centralized repository for all eng0 platform template skills (51 skills)", 51, "med"),
    ("oguzhan18/angular-ecosystem-skills", "ui", "45 skills", 45, "med"),
    ("dembrandt/dembrandt-skills", "ui", "Senior-level UX and design-system knowledge, packaged so your AI agent... (40 skills)", 40, "med"),
    ("Dragoon0x/dragoon-skills", "ui", "design intelligence for ai coding agents. one unified cli, 36 commands... (38 skills)", 38, "med"),
    ("Dzakiamriz22/frontend-pack", "ui", "Premium Frontend Skill Pack for OpenCode - shadcn/ui, TailwindCSS... (38 skills)", 38, "med"),
    ("BintzGavin/helios-skills", "ui", "35 skills", 35, "med"),
    ("syncfusion/maui-toolkit-ui-components-skills", "ui", "Skills for Syncfusion Toolkit for .NET MAUI components. Enable... (35 skills)", 35, "med"),
    ("mgifford/accessibility-skills", "ui", "A collection of Claude Skill to mirror... (32 skills, 2 workflows)", 34, "med"),
    ("dylantarre/design-system-skills", "ui", "Design system skills for agentic coding (29 skills)", 29, "low"),
    ("linegel/threejs-complete-set-of-skill", "ui", "25 expert agent skills for ambitious Three.js WebGPU/TSL scenes... (28 skills, 1 workflows)", 29, "med"),
    ("plugin87/ux-ui-agent-skills", "ui", "Turn Claude into a Senior Design Architect - DTCG design tokens, 42... (17 skills, 12 workflows)", 29, "high"),
    ("BuilderIO/builder-agent-native-starter", "ui", "28 skills", 28, "high"),
    ("plugin87/full-stack-design-skills", "ui", "Framework-agnostic UX/UI & frontend curriculum for Claude Code - 15... (25 skills)", 25, "med"),
    ("flitzrrr/frontend-design-skills", "ui", "Opinionated web design skills from curated sources - one install... (22 skills, 2 rules)", 24, "med"),
    ("laguagu/claude-code-nextjs-skills", "ui", "Claude Code skills for AI apps Next.js 16 AI SDK 7 pgvector bun (22 skills, 2 workflows)", 24, "high"),
    ("scottstts/Threejs-Awesome-Graphics-Agent-Skills", "ui", "A three.js agent skills for producing awesome graphics for scenes and... (24 skills)", 24, "high"),
    ("zivtech/accessibility-skills", "ui", "Accessibility Skills (accessibility-skills): AI skills that plan... (15 skills, 9 workflows)", 24, "med"),
    ("manish1803/nextjs-fullstack-skills", "ui", "23 professional Agent Skills (SKILL.md) for Next.js, React, React... (23 skills)", 23, "med"),
    ("thedesignproject/agent-skills", "ui", "A community-driven collection of skills, prompts, and workflows to... (22 skills)", 22, "high"),
    ("southleft/skills-for-figma", "ui", "Open-source agent skills for the native Figma MCP server - design... (18 skills)", 18, "med"),
    ("thongdn-it/react-agent-skills", "ui", "The Ultimate AI Agent Skills Collection for the React Ecosystem (18 skills)", 18, "med"),
    ("BuilderIO/builder-agent-skills", "ui", "Skills for Builder.io (13 skills, 2 workflows)", 15, "high"),
    ("BuilderIO/skills", "ui", "Skills for coding agents (13 skills)", 13, "high"),
    ("vibe-motion/skills", "ui", "agent skills for vibe motion (13 skills)", 13, "high"),
    ("callstackincubator/agent-skills", "ui", "A collection of agent-optimized React Native skills for AI coding... (10 skills, 2 rules)", 12, "high"),
    ("rusel95/ios-agent-skills", "ui", "Production-tested iOS Agent Skills for Claude Code, Codex, and 40+ AI... (12 skills)", 12, "low"),
    ("analogjs/angular-skills", "ui", "Agent Skills for Angular Developers (10 skills)", 10, "high"),
    ("cuellarfr/design-skills", "ui", "UX and design skills for Claude Code - research, critique... (10 skills)", 10, "med"),
    ("dawitlabs/ui-skills", "ui", "Composable Claude Code skills for UI/UX work - color, accessibility... (10 skills)", 10, "low"),
    ("instantX-research/skills", "ui", "Open source skills for Agent (10 skills)", 10, "med"),
    ("mixa354/threejs-skills", "ui", "Master Three.js skills with curated files to enhance your 3D... (10 skills)", 10, "low"),
    ("nextlevelbuilder/ui-ux-pro-max-skill", "ui", "An AI SKILL that provide design intelligence for building professional... (7 skills, 3 workflows)", 10, "high"),
    ("veelenga/preview-skills", "ui", "Reduce cognitive load when reviewing AI agent work (10 skills)", 10, "low"),
    ("bryntum/skills", "ui", "Official Bryntum AI Skills: structured, agent-ready instructions... (9 skills)", 9, "low"),
    ("hueyexe/frontend-agent-skills", "ui", "Agent skills for frontend UX/UI design that actually looks good (9 skills)", 9, "low"),
    ("majidmanzarpour/threejs-game-skills", "ui", "Agent skills for building playable, polished Three.js browser games... (9 skills)", 9, "high"),
    ("greensock/gsap-skills", "ui", "Official AI skills for GSAP. These skills teach AI coding agents how... (8 skills, 2 rules)", 10, "high"),
    ("vuejs-ai/skills", "ui", "Agent skills for Vue 3 development (8 skills)", 8, "high"),
    ("spences10/svelte-claude-skills", "ui", "7 skills", 7, "high"),
    ("Gentleman-Programming/Gentleman.Dots", "ui", "My personal configuration for LazyVim ! (6 skills)", 6, "high"),
    ("stareezy-1/frontend-architecture-skill", "ui", "Six portable, framework-agnostic frontend Agent Skills (SKILL.md) for... (6 skills)", 6, "med"),
    ("BuilderIO/org-agent-starter", "ui", "5 skills", 5, "high"),
    ("withastro/astro-maintainer-skills", "ui", "Various skills for Astro maintainers when developing and maintaining Astro (5 skills)", 5, "high"),
    ("dtran320/claud3", "ui", "Claude Code plugin: D3.js data visualizations using Tufte principles (1 skills)", 1, "low"),
    # java (23 repos, 597 measured items)
    ("jabrena/plinth", "java", "Plinth is an AI-native engineering toolkit for modern Java enterprise... (119 skills, 22 workflows)", 141, "high"),
    ("JetBrains/skills", "java", "Curated agent skills collection verified by JetBrains (129 skills)", 129, "high"),
    ("heandroro/apm-agents-java", "java", "26 skills, 5 workflows", 31, "med"),
    ("skydoves/compose-performance-skills", "java", "A curated library of Agent Skills focused on Jetpack Compose performance (25 skills)", 25, "high"),
    ("yalishevant/kotlin-backend-agent-skills", "java", "25 skills", 25, "med"),
    ("pluginagentmarketplace/custom-plugin-java", "java", "Java Development Plugin (12 skills, 12 workflows)", 24, "med"),
    ("chrisbanes/skills", "java", "Skills for Kotlin, Jetpack Compose, and Android development (22 skills)", 22, "high"),
    ("yanhaoluo0/AlibabaDevelopmentManualSkills", "java", "SkillsJavaJavaJava (21 skills, 1 rules)", 22, "med"),
    ("mmiani/kotlin-kmp-claude-agent-skills", "java", "Public AI agent skills for Kotlin Multiplatform projects, grounded in... (15 skills, 6 workflows)", 21, "high"),
    ("decebals/claude-code-java", "java", "Reusable AI development infrastructure for Java projects, optimized... (18 skills)", 18, "high"),
    ("Amplicode/spring-skills", "java", "Amplicode Agent Tools (15 skills)", 15, "high"),
    ("javiercamarenatriguero/android-skills", "java", "AI Skills for Android Development focused on best practices and modern... (15 skills)", 15, "med"),
    ("camunda/skills", "java", "Camunda AI Agent skills (13 skills)", 13, "high"),
    ("necatisozer/coding-skills", "java", "Coding standards and best practices for Kotlin, Android, and Compose... (13 skills)", 13, "low"),
    ("ryu-qqq/claude-spring-standards", "java", "AI-powered coding convention enforcement via MCP (Model Context Protocol) (5 skills, 5 workflows)", 10, "low"),
    ("binarywang/WxJava", "java", "Java SDK (5 skills, 1 workflows)", 6, "high"),
    ("Kotlin/kotlin-agent-skills", "java", "A collection of AI agent skills useful for projects using Kotlin language (6 skills)", 6, "high"),
    ("senoritadeveloper01/claude-skills", "java", "A Spring Boot Notes Project built entirely with Claude Code using... (6 skills)", 6, "low"),
    ("spring-ai-community/spring-testing-skills", "java", "SkillsJars for testing Spring applications - curated patterns for JPA... (6 skills)", 6, "high"),
    ("quarkusio/quarkusdev-skills", "java", "Sharable claude skills for the Quarkus Team (5 skills)", 5, "low"),
    ("quarkusio/skills", "java", "Agent skills for developing and maintaining Quarkus applications (3 skills)", 3, "med"),
    ("vaadin/agent-skills", "java", "Agent skills for helping coding agents build, style, test, and secure... (3 skills)", 3, "med"),
    # ecommerce (27 repos, 913 measured items)
    ("finsilabs/awesome-ecommerce-skills", "ecommerce", "178 skills", 178, "med"),
    ("40RTY-ai/shopify-admin-skills", "ecommerce", "Community-maintained AI agent skills for operating Shopify stores... (117 skills)", 117, "high"),
    ("Leooooooow/Awesome-eCommerce-Skills", "ecommerce", "97 skills", 97, "med"),
    ("internet-court/internet-court-skill", "ecommerce", "The trust layer for agent-to-agent commerce - natural-language... (72 skills)", 72, "high"),
    ("navarroido/Woocommerce-skill", "ecommerce", "56 skills", 56, "med"),
    ("furan917/magento-ai-toolkit", "ecommerce", "Collection of Agents and Skills for Magento (28 skills, 12 workflows)", 40, "med"),
    ("appeeky/stripe-skills", "ecommerce", "AI agent skills that make your assistant a full Stripe expert. Covers... (35 skills)", 35, "med"),
    ("maxnorm/magento2-agent-skills", "ecommerce", "A collection of specialized agent skills for Magento 2 development... (30 skills)", 30, "med"),
    ("OrcaQubits/agentic-commerce-skills-plugins", "ecommerce", "Skills & plugins for agentic commerce : UCP, ACP, AP2, A2A, WebMCP... (15 skills, 15 workflows)", 30, "med"),
    ("spree/agent-skills", "ecommerce", "Agent skills for Spree Commerce - works with Claude Code, Codex... (26 skills, 3 workflows)", 29, "high"),
    ("LokiCheckout/loki-checkout-ai-skills", "ecommerce", "AI skills for Loki Checkout (28 skills)", 28, "med"),
    ("hiberus-magento/ai-tools", "ecommerce", "AI-powered skills for Magento 2. This collection extends AI assistants... (16 skills, 6 workflows)", 22, "med"),
    ("Shopify/Shopify-AI-Toolkit", "ecommerce", "Agent plugins/extensions for CLIs and IDEs (21 skills)", 21, "high"),
    ("algolia/skills", "ecommerce", "Algolia skills for AI Agents (18 skills, 2 workflows)", 20, "high"),
    ("biggora/e-commerce-plugin-skills", "ecommerce", "AI skills for e-commerce plugin development (18 skills, 2 workflows)", 20, "med"),
    ("emartos/prestashop-skills", "ecommerce", "A collection of reusable ChatGPT skills for building, reviewing... (20 skills)", 20, "med"),
    ("Shopify/agent-skills", "ecommerce", "Shopify skills for agent collaboration (15 skills)", 15, "high"),
    ("amanamabasiakpan/Claude-Skills-for-eCommerce", "ecommerce", "eCommerce email marketing skill for Claude Code. Complete playbook for... (14 skills)", 14, "low"),
    ("bagisto/agent-skills", "ecommerce", "Bagisto's official collection of agent skills (12 skills)", 12, "high"),
    ("lvsao/shopify-skill-hub", "ecommerce", "Open-Source Shopify Skill Hub for Solopreneurs (12 skills)", 12, "low"),
    ("kgelster/awesome-ecom-skills", "ecommerce", "Shopify agency playbooks as Claude agent skills: catalog cleanup, SEO... (10 skills)", 10, "med"),
    ("magendooro/magento-claude-skills", "ecommerce", "Claude Code skills for Magento 2 / Adobe Commerce - interact with your... (10 skills)", 10, "med"),
    ("dodopayments/skills", "ecommerce", "Agent Skills for Dodo Payments (8 skills)", 8, "med"),
    ("saleor/agent-skills", "ecommerce", "5 skills", 5, "high"),
    ("tuanhaviet22/magento-skills", "ecommerce", "Magento 2 skills (5 skills)", 5, "low"),
    ("PrestaShop/skills", "ecommerce", "Set of skills for AI agents (3 skills)", 3, "med"),
    ("wiebekaai/ecommerce-skills", "ecommerce", "Claude Code skills for ecommerce management tasks (3 skills)", 3, "low"),
    # infra (28 repos, 869 measured items)
    ("MicrosoftDocs/Agent-Skills", "infra", "Curated Agent Skills for Microsoft & Azure - giving AI coding... (191 skills)", 191, "high"),
    ("BagelHole/DevOps-Security-Agent-Skills", "infra", "Agent-ready DevOps, security, infrastructure, and compliance knowledge... (163 skills)", 163, "med"),
    ("chaterm/terminal-skills", "infra", "Public Agent Skills for Terminal and Kubernetes (63 skills)", 63, "high"),
    ("Aidas-dev/k8s-agent-skills", "infra", "Agent skills for Kubernetes cluster operations - Cilium, Talos, Flux... (62 skills)", 62, "med"),
    ("grafana/skills", "infra", "49 skills", 49, "high"),
    ("aws-samples/sample-apex-skills", "infra", "Curated agentic AI skills for AWS platform engineering, delivered... (29 skills, 17 workflows)", 46, "med"),
    ("lgbarn/devops-skills", "infra", "DevOps skills for Claude Code: Terraform/OpenTofu workflows, AWS... (21 skills, 15 workflows)", 36, "med"),
    ("anmolnagpal/devops-skills", "infra", "Multi-tool DevOps skills for Claude Code, Cursor, and Codex... (18 skills, 17 rules)", 35, "med"),
    ("kcns008/cluster-skills", "infra", "A collection of skills for AI coding agents working with Kubernetes... (19 skills, 13 workflows)", 32, "med"),
    ("oci-ai-architects/cline-oci-ai-architect-skills", "infra", "Cline skills, rules, and workflows for AI Architects. Cross-platform... (14 skills, 2 rules, 11 workflows)", 27, "med"),
    ("qwedsazxc78/devops-ai-skill", "infra", "Cross-platform DevOps AI Skill Pack - Horus (IaC) + Zeus (GitOps)... (14 skills, 7 workflows)", 21, "med"),
    ("foxj77/claude-code-skills", "infra", "Claude Code skills for Kubernetes platform engineering, GitOps, and... (19 skills)", 19, "med"),
    ("pulumi/agent-skills", "infra", "15 skills", 15, "high"),
    ("sakiphan/claude-devops-skills", "infra", "11 skills", 11, "low"),
    ("stoleas/ansible-skills", "infra", "Comprehensive Ansible automation skills following Red Hat Communities... (11 skills)", 11, "low"),
    ("NotHarshhaa/devops-skills", "infra", "A collection of reusable DevOps Agent Skills for incident response... (10 skills)", 10, "low"),
    ("thomast1906/github-copilot-skills-terraform", "infra", "Template repository providing specialized GitHub Copilot agents and... (5 skills, 5 workflows)", 10, "med"),
    ("fluxcd/agent-skills", "infra", "Skills to transform AI Agents into GitOps Engineers (6 skills, 2 workflows)", 8, "high"),
    ("leogallego/ai-skills-ansible", "infra", "A collection of AI skills for Ansible automation development... (8 skills)", 8, "med"),
    ("sysdig/skills", "infra", "Sysdig agentic AI skills and plugins (7 skills)", 7, "high"),
    ("ahmedasmar/devops-claude-skills", "infra", "A Claude Code Skills Marketplace for DevOps workflows (6 skills)", 6, "high"),
    ("antoniodiaz02/opencode-devops-skills", "infra", "DevOps Skills Collection for Claude Code and OpenCode - Terraform... (6 skills)", 6, "low"),
    ("openshift/agentic-skills", "infra", "OpenShift Container Platform skills for AI agents and OpenShift (5 skills)", 5, "low"),
    ("kubernetes-sigs/agent-sandbox", "infra", "agent-sandbox enables easy management of isolated, stateful, singleton... (4 skills)", 4, "med"),
    ("minio/skills", "infra", "Official MinIO Agent Skills - install with: npx skills add... (2 skills)", 2, "med"),
    ("LukasNiessen/kubernetes-skill", "infra", "Kubernetes Skill for Claude Code and Codex. LLMs hallucinate a lot... (1 skills)", 1, "med"),
    ("portainer/portainer-skills", "infra", "AI agent skills for Portainer (1 skills)", 1, "med"),
    # security (2 repos, 830 measured items)
    ("mukul975/Anthropic-Cybersecurity-Skills", "security", "817 structured cybersecurity skills for AI agents Mapped to 6... (817 skills)", 817, "high"),
    ("superagent-ai/skills", "security", "A collection of security skills (13 skills)", 13, "high"),
    # general (87 repos, 7616 measured items)
    ("affaan-m/ECC", "general", "The agent harness performance optimization system. Skills, instincts... (857 skills, 1 rules, 733 workflows)", 1591, "high"),
    ("vibeeval/vibecosystem", "general", "AI software team for Claude Code - 138 agents, 295 skills, 73 hooks... (299 skills, 6 rules, 138 workflows)", 443, "high"),
    ("j4flmao/agent-skills", "general", "432 skills, 2 rules, 3 workflows", 437, "med"),
    ("asgard-ai-platform/skills", "general", "301 open-source coding agent skills across 22 domains - methodology... (314 skills)", 314, "high"),
    ("nWave-ai/nWave", "meta", "AI agents that guide you from idea to working code, with you in... (151 skills, 130 workflows)", 281, "high"),
    ("anthropics/knowledge-work-plugins", "general", "Plugins for knowledge workers in Claude Cowork: sales, finance, legal... (252 skills, 20 workflows)", 272, "high"),
    ("shinpr/claude-code-workflows", "meta", "Recipe-driven development workflows for Claude Code: plan, design, build and review recipes with subagent orchestration and role agents (42 skills, 24 workflows)", 66, "high"),
    ("OneWave-AI/claude-skills", "general", "172 production-ready Claude Code skills for sales, marketing, design... (204 skills)", 204, "high"),
    ("doccker/cc-use-exp", "general", "Claude CodeAntigravityGemini CLICodexCursor  (143 skills, 7 rules, 48 workflows)", 198, "high"),
    ("wanshuiyin/Auto-claude-code-research-in-sleep", "general", "ARIS (Auto-Research-In-Sleep) - Lightweight Markdown-only skills for... (185 skills)", 185, "high"),
    ("rshankras/claude-code-apple-skills", "general", "Claude Code skills for Apple platform development (iOS, macOS, iPadOS)... (183 skills)", 183, "high"),
    ("nexscope-ai/eCommerce-Skills", "ecommerce", "E-commerce skills for AI agents - product research, marketing... (162 skills)", 162, "high"),
    ("Owl-Listener/designer-skills", "ui", "Designer Skills Collection: agentic skills, commands, and plugins for... (96 skills, 29 workflows)", 125, "high"),
    ("guanyang/open-agent-hub", "general", "A lightweight, zero-dependency CLI tool to manage and activate... (106 skills, 8 workflows)", 114, "high"),
    ("phuryn/pm-skills", "general", "PM Skills Marketplace: 100+ agentic skills, commands, and plugins... (68 skills, 42 workflows)", 110, "high"),
    ("browser-act/skills", "general", "Browser automation CLI built for AI agents. Break through anti-bot... (103 skills)", 103, "high"),
    ("forcedotcom/sf-skills", "general", "Salesforce's curated collection of agent skills for building... (102 skills)", 102, "high"),
    ("majiayu000/spellbook", "general", "Cross-runtime skills for Claude Code, Codex, and multi-agent workflows (90 skills, 8 workflows)", 98, "high"),
    ("openakita/openakita", "general", "An open-source AI assistant framework with skills and agent architecture (92 skills, 6 rules)", 98, "high"),
    ("google/skills", "infra", "Agent Skills for Google products and technologies (187 skills)", 187, "high"),
    ("SpaceZephyr/myskill", "general", "95 skills", 95, "high"),
    ("dpearson2699/swift-ios-skills", "general", "Agent Skills for iOS 26+, Swift 6.3, SwiftUI, and modern Apple frameworks (86 skills)", 86, "high"),
    ("inference-sh/skills", "general", "inference.sh Agent skills for using our API to give your agents access... (86 skills)", 86, "high"),
    ("product-on-purpose/pm-skills", "general", "68 plug-and-play, best-practice product management skills for AI... (69 skills, 17 workflows)", 86, "high"),
    ("zhaoxuya520/reverse-skill", "security", "Reverse Engineering / Authorized Penetration Testing / Security... (83 skills)", 83, "high"),
    # "design" here is prompt/agent design (chain-of-thought-design, guardrail-
    # design, trust-calibration), not interface design -- hence `ai`, not `ui`.
    # est_items was 80: the old count read `claude-plugin/<pack>/commands/x.md`
    # and `commands/<pack>/x.md` as two commands rather than one mirrored pair.
    ("Owl-Listener/ai-design-skills", "ai", "AI Design Skills Collection: agentic skills, commands, and plugins for... (44 skills, 18 workflows)", 62, "high"),
    ("ninehills/skills", "general", "My LLM skills (78 skills)", 78, "high"),
    ("deanpeters/Product-Manager-Skills", "general", "Product Management skills framework built on battle-tested methods for... (70 skills, 6 workflows)", 76, "high"),
    ("jamditis/claude-skills-journalism", "general", "Claude Code skills for journalism, media, and academia - verification... (60 skills, 15 workflows)", 75, "high"),
    ("Houseofmvps/ultraship", "general", "'ULTRASHIP' Claude Code plugin - 39 skills, 33 tools, 11 agents for... (45 skills, 29 workflows)", 74, "high"),
    ("jame581/GodotPrompter", "general", "Agentic skills framework for Godot 4.x. Domain-specific skills for AI... (65 skills, 9 workflows)", 74, "high"),
    ("SamurAIGPT/Generative-Media-Skills", "general", "Multi-modal Generative Media Skills for AI Agents (Claude Code... (73 skills)", 73, "high"),
    ("tradermonty/claude-trading-skills", "general", "Claude Code skills for equity investors and traders - market analysis... (70 skills, 3 workflows)", 73, "high"),
    ("anbeime/skill", "general", "Skills 72 Github Skills Star (72 skills)", 72, "high"),
    ("JasonColapietro/suede-creator-skills", "marketing", "67 open-source Agent Skills for Claude Code and Codex: Full Send... (67 skills)", 67, "high"),
    ("first-fluke/oh-my-agent", "general", "Portable, vendor-agnostic agent harness for project-specific skills... (33 skills, 33 workflows)", 66, "high"),
    ("wondelai/skills", "general", "Wondel.ai Agent Skills - Business, Marketing, UX & Coding Frameworks... (62 skills, 1 rules)", 63, "high"),
    ("minhnv0807/ai-business-skills", "marketing", "Bilingual VN/global marketing SOP packs: plans, content calendars, campaign briefs, ad copy, reporting", 169, "high"),
    ("LigphiDonk/Oh-my--paper", "general", "A Claude Code plugin that turns your terminal into an autonomous... (35 skills, 26 workflows)", 61, "high"),
    ("AgriciDaniel/claude-ads", "marketing", "Paid-media operations across 12 ad platforms: audits, budgets, creative, landing pages, attribution", 59, "high"),
    ("whawkinsiv/solo-founder-skills", "general", "Skillset optimized for solo, bootstrapped, and non-technical founders... (58 skills, 1 workflows)", 59, "high"),
    ("Aperivue/medsci-skills", "general", "Agent Skills for medical research - literature search... (58 skills)", 58, "high"),
    ("briiirussell/cybersecurity-skills", "security", "Cybersecurity skills for AI coding agents (Claude Code, Cursor, Codex) (29 skills, 29 rules)", 58, "high"),
    ("Pluviobyte/rnskill", "general", "AI Agent Skills (56 skills)", 56, "high"),
    ("SethGammon/Citadel", "meta", "The operating layer for Claude Code + OpenAI Codex: persistent project... (49 skills, 7 workflows)", 56, "high"),
    ("Affitor/affiliate-skills", "marketing", "50 AI agent skills for affiliate marketing. Research trending content... (54 skills)", 54, "high"),
    ("nanocoai/nanoclaw", "meta", "A lightweight alternative to OpenClaw that runs in containers for... (54 skills)", 54, "high"),
    ("skydoves/android-testing-skills", "devops", "A set of skills for Android testing: Compose UI, AndroidX Test, JVM... (54 skills)", 54, "high"),
    ("AlpacaLabsLLC/skills-for-architects", "general", "Claude Code skills for architecture, real estate, and workplace... (46 skills, 7 workflows)", 53, "high"),
    ("steipete/agent-scripts", "general", "Scripts for agents, shared between my repositories (53 skills)", 53, "high"),
    ("luongnv89/claude-howto", "general", "A visual, example-driven guide to Claude Code - from basic concepts to... (31 skills, 20 workflows)", 51, "high"),
    ("swyxio/skills", "general", "Agent skills for Claude Code and other AI agents (46 skills)", 46, "high"),
    ("AgriciDaniel/claude-seo", "marketing", "Technical and content SEO: audits, backlinks, schema, clustering, local, international and ecommerce", 51, "high"),
    ("cheaper-inference/OmniRoute", "ai", "Free MIT AI gateway: one endpoint over many model providers, plus CLI, routing and eval skills (53 skills, 1 workflows)", 54, "high"),
    ("intellectronica/agent-skills", "general", "@intellectronica's agent skills (44 skills)", 44, "high"),
    ("davidondrej/skills", "general", "access to david ondrej's personal agent skills (42 skills)", 42, "high"),
    ("xuzhougeng/wisp-science", "general", "Open-source, local-first desktop AI research workbench for scientific... (42 skills)", 42, "high"),
    ("butterbase-ai/butterbase-skills", "backend", "Plugin for Butterbase.ai (40 skills)", 40, "high"),
    ("appeeky/aso-skills", "marketing", "AI agent skills for App Store Optimization (ASO) and app marketing... (40 skills)", 40, "high"),
    ("Ar9av/obsidian-wiki", "general", "Framework for AI agents to build and maintain a digital brain through... (37 skills, 1 rules, 1 workflows)", 39, "high"),
    ("AIPentest/CyberStrikeAI", "security", "The system of action for AI-native cybersecurity-where intent becomes... (23 skills, 16 workflows)", 40, "high"),
    ("modiqo/skillspec", "meta", "SkillSpec makes agent skills followable, testable, and provable with... (39 skills)", 39, "high"),
    ("mrgoonie/claudekit-skills", "general", "All powerful skills of ClaudeKit.cc! (31 skills, 8 workflows)", 39, "high"),
    ("NTCoding/claude-skillz", "general", "Random Claude skills for common, simple programming tasks (22 skills, 17 workflows)", 39, "high"),
    ("AgriciDaniel/claude-blog", "marketing", "Claude Code blog skill suite: 30 sub-skills, 5 agents, 5-gate v1.9.0... (33 skills, 5 workflows)", 38, "high"),
    ("jvm-skills/jvm-skills", "general", "36 skills", 36, "high"),
    ("24kchengYe/human-skill-tree", "general", "AI-Powered Skill Tree for Lifelong Human Learning. 30+ skills from... (34 skills)", 34, "high"),
    ("EveryInc/compound-engineering-plugin", "meta", "Official Compound Engineering plugin for Claude Code, Codex, Cursor... (44 skills, 12 workflows)", 56, "high"),
    ("microsoft/azure-skills", "infra", "Official agent plugin providing skills and MCP server configurations... (33 skills)", 33, "high"),
    ("OthmanAdi/planning-with-files", "meta", "Persistent file-based planning for AI coding agents and long-running... (18 skills, 15 workflows)", 33, "high"),
    ("bear2u/my-skills", "general", "32 skills", 32, "high"),
    ("beshuaxian/higgsfield-seedance2-jineng", "general", "Seedance 2.0 Higgsfield | 15 Claude prompt skills for AI video... (30 skills)", 30, "high"),
    ("Dynatrace/dynatrace-for-ai", "infra", "Skills, prompts, and instructions for building AI agents on top of... (30 skills)", 30, "high"),
    ("getsentry/skills", "general", "Agent Skills used by the Sentry team for development (28 skills, 2 workflows)", 30, "high"),
    ("zrt-ai-lab/opencode-skills", "general", "OpenCode/Claude Code AI Agent (30 skills)", 30, "high"),
    ("OpenSenseNova/SenseNova-Skills", "general", "Modular SenseNova skills for building AI-powered office assistants and... (29 skills)", 29, "high"),
    ("staskh/trading_skills", "general", "Claude powered advisor system for option traders (28 skills)", 28, "high"),
    ("chujianyun/skills", "general", "WuMing's Claude Skills (26 skills, 1 workflows)", 27, "high"),
    ("quodsoler/unreal-engine-skills", "general", "Unreal Engine C++ skills for AI coding agents. 27 skills covering... (27 skills)", 27, "high"),
    ("Soju06/codex-lb", "meta", "Codex/ChatGPT multiple account load balancer & proxy with usage... (17 skills, 10 workflows)", 27, "high"),
    ("Weizhena/Deep-Research-skills", "general", "Structured deep research skill for Claude Code/Open Code/Codex with... (20 skills, 7 workflows)", 27, "high"),
    ("gaasher/Agent-Loop-Skills", "general", "Loop until it's better - drop-in agentic loops (autoresearch... (25 skills)", 25, "high"),
    ("cloudflare/skills", "infra", "Skills for teaching agents how to build on Cloudflare (11 skills, 1 rules, 2 workflows)", 14, "high"),
    ("obra/superpowers", "meta", "An agentic skills framework & software development methodology that works (14 skills)", 14, "high"),
    ("ReScienceLab/opc-skills", "general", "Agent Skills for Solopreneurs (13 skills)", 13, "high"),
    ("multica-ai/andrej-karpathy-skills", "meta", "A single CLAUDE.md file to improve Claude Code behavior, derived from... (1 skills, 1 rules)", 2, "med"),
    # meta (27 repos, 4564 measured items)
    ("composio-community/awesome-codex-skills", "meta", "A curated list of practical Codex skills for automating workflows... (880 skills)", 880, "high"),
    ("github/awesome-copilot", "meta", "Community-contributed instructions, agents, skills, and configurations... (475 skills, 196 rules, 242 workflows)", 913, "high"),
    ("Microck/ordinary-claude-skills", "meta", "An unappealing collection of Claude Skills and resources (416 skills)", 416, "high"),
    ("PramodDutta/qaskills", "meta", "QA Skills Directory QA Skills is a curated directory of... (416 skills)", 416, "high"),
    # Reads like an index, ships a corpus: 390 single-purpose front-end checks
    # (`aria-*`, `accessible-*`, `alt-text`), so it is `ui`, not `meta`.
    ("thedaviddias/Front-End-Checklist", "ui", "The essential checklist for modern web development, for humans and AI... (390 skills)", 390, "high"),
    ("rmyndharis/antigravity-skills", "meta", "A curated collection of Agent Skills for Google Antigravity (306 skills)", 306, "high"),
    ("pproenca/dot-skills", "meta", "A collection of AI agent skills following the Agent Skills open format (207 skills)", 207, "high"),
    ("indranilbanerjee/digital-marketing-pro", "meta", "Open-source AI marketing plugin for agencies & in-house teams - 158... (158 skills, 42 workflows)", 200, "high"),
    ("claude-office-skills/skills", "meta", "A curated collection of practical Claude Skills for real-world office... (137 skills, 1 rules, 6 workflows)", 144, "high"),
    ("mohitmishra786/low-level-dev-skills", "meta", "A curated suite of AI agent skills for systems and low-level... (142 skills)", 142, "high"),
    ("glebis/claude-skills", "meta", "Collection of Claude Code skills for enhanced AI workflows (109 skills)", 109, "high"),
    ("elementalsouls/Claude-BugHunter", "meta", "A Claude Code skill bundle for bug hunting and external red-team work... (82 skills, 15 workflows)", 97, "high"),
    # Every item is a visual style -- `brutalism`, `claymorphism`, `bento`,
    # `editorial` -- which is why the item names, not the blurb, decided it.
    ("bergside/awesome-design-skills", "ui", "List of 67 awesome DESIGN.md and SKILL.md design skill files for... (67 skills)", 67, "high"),
    ("spencerpauly/awesome-cursor-skills", "meta", "A curated list of awesome skills for Cursor (65 skills)", 65, "high"),
    ("SnailSploit/Claude-Red", "meta", "claude-red is a curated library of offensive security skills designed... (58 skills)", 58, "high"),
    ("bobmatnyc/claude-mpm-skills", "meta", "Curated collection of Claude Code skills for intelligent project... (57 skills)", 57, "high"),
    ("nexscope-ai/Amazon-Skills", "meta", "Free AI agent skills for Amazon sellers- keyword research, competitor... (52 skills)", 52, "high"),
    ("samber/cc-skills-golang", "meta", "A collection of Golang agentic skills that works (46 skills)", 46, "high"),
    # Re-hosts other authors' plugins after review (ffuf, ghidra, the openai-*
    # set), so it is a marketplace like claude-plugins-official, not a domain.
    ("trailofbits/skills-curated", "meta", "Curated, community-vetted Claude Code plugin marketplace (31 skills, 5 workflows)", 36, "high"),
    ("jdrhyne/agent-skills", "meta", "A collection of AI agent skills for Clawdbot, Claude Code, Codex (34 skills)", 34, "high"),
    ("mxyhi/ok-skills", "meta", "Curated AI coding agent skills and AGENTS.md playbooks for Codex... (34 skills)", 34, "high"),
    ("nimrodfisher/data-analytics-skills", "meta", "A comprehensive list of Claude skills for a wide range of data... (33 skills)", 33, "high"),
    ("Prat011/awesome-llm-skills", "meta", "A curated list of awesome LLM and AI Agent Skills, resources and tools... (31 skills)", 31, "high"),
    ("lingxling/awesome-skills-cn", "meta", "Skillscn+7000+Skillsclaude skills (11w+Star) | awesome-openclaw-skills... (29 skills, 1 workflows)", 30, "high"),
    ("Paramchoudhary/ResumeSkills", "meta", "A collection of AI agent skills focused on resume optimization, job... (29 skills)", 29, "high"),
    ("QinghongLin/data2story-skill", "meta", "Data Journalist Agent: Transforming Data into Verifiable Multimodal Story (29 skills)", 29, "high"),
    ("muratcankoylan/Agent-Skills-for-Context-Engineering", "ai", "Context-engineering skills for agents: compression, memory systems, multi-agent patterns, tool design, evaluation (24 skills)", 24, "high"),
    # --- end 2026-07 batch ---
    # --- 2026-08 batch: design/taste packs, plus one framework repo ---------
    # est_items measured with scripts/measure_registry.py, which counts an item
    # once however many agents it is rendered for. That matters here more than
    # in earlier batches: these packs ship a copy per agent dotdir, so a raw
    # walk of pbakaus/impeccable reports 40 items for the handful it has.
    ("pbakaus/impeccable", "ui", "The design language that makes your AI harness better at design - shape/critique/polish plus finish-review, asset and documenter subagents, rendered for 14 agents (2 skills, 7 workflows)", 9, "high"),
    ("Leonxlnx/taste-skill", "ui", "Anti-slop frontend design taste: one skill for company websites with one design system, real photographs and real product UI (1 skill)", 1, "high"),
    ("alchaincyf/huashu-design", "ui", "Huashu Design - HTML-native design skill: hi-fi prototypes, slides, animation, 20 design philosophies, 5-axis review, MP4 export (1 skills)", 1, "high"),
    # Not a registry by intent: the framework repo ships agent skills next to
    # the product (packages/playwright-core/src/tools/skills) and the Playwright
    # Agents that `playwright init-agents` installs. Tapping it clones the whole
    # framework, so it is worth it for the planner/generator/healer, not as a
    # cheap pull.
    ("microsoft/playwright", "devops", "Official Playwright repo - the agent skills it ships (CLI, trace, component testing) plus the test planner/generator/healer agents (11 skills, 13 workflows)", 24, "high"),
    # --- end 2026-08 batch ---

# --- backend (2026-10 sweep) -------------------------------------------------
# Databases, durable execution, auth, payments, APIs and backend frameworks:
# the biggest gap the catalogue had once Java/Spring and infra were curated.
# Official vendor repos first, then community packs for languages that have
# none (Rails, Elixir, Go, Node, Django, PHP). Counts are
# `scripts/measure_registry.py` against a fresh sparse clone. Left out on
# purpose: actionbook/rust-skills (drives the user's logged-in Chrome to
# scrape social sites), trpc/trpc (two alwaysApply contributor rules would
# write "always use pnpm" into a user's context file), get-convex/agent-skills
# (generated stubs, one pipes curl into bash), hookdeck/webhook-skills (175
# generated near-duplicates), fastapi/fastapi (one skill in a 21 MB clone).
    ("timescale/pg-aiguide", "backend", "Official Timescale: Postgres table design, zero-downtime migrations, schema exploration, hypertables", 12, "high"),
    ("planetscale/skills", "backend", "Official PlanetScale DB ops: Postgres/Vitess schema-change safety review, Query Insights, schema recommendations", 15, "high"),
    ("planetscale/database-skills", "backend", "Official PlanetScale: MySQL/InnoDB, Postgres, Vitess and sharded-Postgres guidance", 4, "high"),
    ("neondatabase/agent-skills", "backend", "Official Neon: serverless Postgres, branching, connection pooling, auth, egress tuning", 9, "high"),
    ("neondatabase/postgres-skills", "backend", "Official Neon, vendor-neutral Postgres 14-18: schema, indexing, EXPLAIN, locking", 2, "med"),
    ("prisma/skills", "backend", "Official Prisma ORM: client API, CLI and migrations, Postgres setup, v7 and MongoDB upgrades", 10, "high"),
    ("cockroachlabs/cockroachdb-skills", "backend", "Official CockroachDB: SQL and transaction design, multi-region apps, MOLT migration, ops", 34, "high"),
    ("MariaDB/skills", "backend", "Official MariaDB: query optimisation, replication/HA, temporal tables, vector search", 8, "high"),
    ("neo4j-contrib/neo4j-skills", "backend", "Neo4j: Cypher, graph modelling, query tuning, drivers for Go/Java/JS/Python/.NET", 29, "high"),
    ("supabase/agent-skills", "backend", "Official Supabase: platform (Auth/RLS, Edge Functions, Storage, Realtime) plus Postgres best practices", 2, "high"),
    ("upstash/skills", "backend", "Official Upstash: serverless Redis, QStash queues, durable Workflow, rate limiting, vector", 14, "high"),
    ("tursodatabase/agent-skills", "backend", "Official Turso: embedded SQLite-compatible database SDKs, vector/FTS, sync", 2, "med"),
    ("valkey-io/valkey-skills", "backend", "Official Valkey app-dev: caching, sessions, locks, queues, rate limiting, clustering", 1, "med"),
    ("firebase/agent-skills", "backend", "Official Firebase: Firestore, Data Connect (Postgres/GraphQL), Auth, security rules", 14, "high"),
    ("appwrite/skills", "backend", "Official Appwrite: CLI (config, functions, CI) plus server SDKs for ten languages", 11, "high"),
    ("render-oss/skills", "backend", "Official Render: web services, workers, cron jobs, Postgres, Key Value, deploys", 21, "high"),
    ("denoland/skills", "backend", "Official Deno: runtime and toolchain, Deno Deploy (KV, databases), npm interop", 5, "high"),
    ("medusajs/medusa-agent-skills", "backend", "Official Medusa commerce backend: modules, workflows, API routes, migrations", 18, "high"),
    ("encoredev/skills", "backend", "Official Encore.ts and Encore Go: APIs, services, databases and migrations, pub/sub, cron", 31, "high"),
    ("honojs/skills", "backend", "Official Hono: routing, middleware, Zod/Valibot validation, streaming, RPC client", 2, "high"),
    ("zeromicro/zero-skills", "backend", "Official go-zero: REST/RPC services, goctl, sqlx/Mongo/Redis, resilience patterns", 1, "med"),
    ("laravel/agent-skills", "backend", "Official Laravel: Cloud deploys, Nightwatch APM, starter-kit upgrades", 4, "med"),
    ("astral-sh/claude-code-plugins", "backend", "Official Astral Python toolchain: uv projects and dependencies, ruff, ty", 3, "high"),
    ("apollographql/skills", "backend", "Official Apollo GraphQL: Apollo Server, Federation, Router config, REST connectors", 15, "high"),
    ("Kong/ai-marketplace", "backend", "Official Kong: decK gateway config, Konnect API catalog/publishing, app auth, AI gateway", 22, "med"),
    ("confluentinc/agent-skills", "backend", "Official Confluent: Kafka Java/Python clients, Kafka Streams, Flink SQL, schema registry", 17, "high"),
    ("inngest/inngest-skills", "backend", "Official Inngest TypeScript SDK: durable functions, steps, events, concurrency and throttling", 15, "high"),
    ("triggerdotdev/skills", "backend", "Official Trigger.dev: durable tasks with retries, queues, concurrency, idempotency, cron", 6, "high"),
    ("vercel/workflow", "backend", "Official Vercel Workflow SDK: durable/resumable workflows, porting from Temporal/Inngest", 10, "high"),
    ("dbos-inc/agent-skills", "backend", "Official DBOS: Postgres-backed durable workflows for Python, TypeScript, Go and Java", 4, "high"),
    ("temporalio/skill-temporal-developer", "backend", "Official Temporal: workflows, activities, workers, determinism and versioning", 1, "high"),
    ("stripe/ai", "backend", "Official Stripe: integration best practices, API/SDK/webhook upgrades, Connect, billing", 14, "high"),
    ("resend/resend-skills", "backend", "Official Resend: transactional email API/SDK, inbound webhooks, deliverability", 5, "high"),
    ("better-auth/skills", "backend", "Official Better Auth: setup, email/password, organisations/RBAC, 2FA, hardening", 8, "high"),
    ("auth0/agent-skills", "backend", "Official Auth0: API/JWT protection for Express, Fastify, FastAPI, Django and more", 1, "high"),
    ("workos/skills", "backend", "Official WorkOS: AuthKit, SSO, Directory Sync, RBAC/FGA, audit logs", 2, "high"),
    ("clerk/skills", "backend", "Official Clerk: backend API, auth setup, webhooks, organisations, framework SDKs", 22, "high"),
    ("mcollina/skills", "backend", "Node.js by Fastify's author: Fastify APIs, Node+TypeScript, Node core internals, OAuth", 11, "high"),
    ("spf13/go-skills", "backend", "Idiomatic Go through 1.25: HTTP servers, slog, concurrency, testing, spec review", 7, "high"),
    ("oliver-kriska/claude-elixir-phoenix", "backend", "Elixir/Phoenix: Ecto, N+1, Oban, OTP, LiveView, Ash, deploys, security review", 258, "high"),
    ("ThibautBaissac/rails_ai_agents", "backend", "Rails: API versioning, Solid Queue, Postgres, caching, multi-tenancy, migrations", 126, "high"),
    ("palkan/layered-rails-skills", "backend", "Layered Rails architecture: callbacks, service objects, extraction reviews", 11, "high"),
    ("marckohlbrugge/37signals-skills", "backend", "37signals-style Rails: jobs, migrations, webhooks, multi-tenancy, Minitest", 8, "med"),
    ("dev-toolings/superpowers-symfony", "backend", "Symfony 7/8: API Platform, Doctrine ORM 3, Messenger, voters, CQRS", 91, "med"),
    ("jpcaparas/superpowers-laravel", "backend", "Laravel: Eloquent N+1, queues/Horizon, validation, policies, migrations, HTTP client", 102, "med"),
    ("vintasoftware/django-ai-plugins", "backend", "Django: ORM, DRF class-based views, Celery, zero-downtime migrations", 6, "high"),
    ("duckdb/duckdb-skills", "data", "Official DuckDB: SQL, attaching databases, reading/converting CSV/Parquet/JSON", 9, "high"),
    ("ClickHouse/agent-skills", "data", "Official ClickHouse: schema and query best practices, architecture advisor, chDB", 11, "high"),
    ("aws/agent-toolkit-for-aws", "infra", "Official AWS: DynamoDB/Aurora, Lambda/API Gateway/Step Functions, SQS/SNS, SDKs, networking", 166, "high"),
    ("hashicorp/agent-skills", "infra", "Official HashiCorp: Terraform provider authoring, testing and style, Vault, Packer", 20, "high"),
    ("datadog-labs/agent-skills", "infra", "Official Datadog: APM onboarding, logs, monitors, data streams, cloud integrations", 52, "high"),
    ("honeycombio/agent-skill", "infra", "Official Honeycomb: OpenTelemetry SDK setup and migration, SLOs, triggers, queries", 14, "high"),
    ("ollygarden/opentelemetry-agent-skills", "infra", "Vendor-neutral OpenTelemetry: Collector/OTTL, semantic conventions, SDKs for six languages", 20, "high"),
    ("getsentry/sentry-for-ai", "infra", "Official Sentry: SDK setup across platforms, tracing, logs, fixing issues (replaces sentry-agent-skills)", 36, "high"),
    ("OWASP/secure-agent-playbook", "security", "Official OWASP: API/web Top 10 review, dependency and secrets scanning, ASVS guidance", 25, "high"),

# --- marketing / CRM / email / outreach (2026-08 sweep) ----------------------
# Registries whose *items* are named `cold-email`, `email-sequence`,
# `crm-integration`, `hubspot-setup`, `apollo-outreach`, `lead-routing`. The
# sweep read item names, never READMEs: every repo here describes itself as
# "skills for Claude Code / Cursor / Codex" first, which is why four of them
# were already carried under `writing` and `general`. Counts are
# `scripts/measure_registry.py` against a fresh clone, so a repo that renders
# one copy per agent is credited once. Ordered by adoption within the batch;
# the CRM rows are the least-starred and the most load-bearing, since they are
# the only coverage the domain has for the CRM half of its own name.
    ("zubair-trabzada/geo-seo-claude", "marketing", "GEO / AI-search optimisation: citability scoring, AI-crawler analysis, schema, brand mentions", 21, "high"),
    ("ericosiu/ai-marketing-skills", "marketing", "Growth experiments, cold outbound, sales pipeline, content ops and revenue intelligence", 27, "high"),
    ("nowork-studio/notfair-plugin", "marketing", "SEO, GEO and Google/Meta ads: keyword research, audits, ad copy, landing pages, analytics", 90, "high"),
    ("aaron-he-zhu/aaron-marketing-skills", "marketing", "Marketing staff across narrative, SEO/GEO, social, email, paid, influencer and launch, with auditor gates", 128, "high"),
    ("zubair-trabzada/ai-marketing-claude", "marketing", "Site audit through to email sequences, ad campaigns, content calendars and client-ready reports", 20, "high"),
    ("zubair-trabzada/ai-sales-team-claude", "marketing", "Sales outreach workflow: ICP, prospecting, qualification, objection handling, follow-up", 19, "high"),
    ("LeoYeAI/openclaw-marketing-skills", "marketing", "Cold email, email sequences, churn prevention, CRO, copywriting and paid ads", 39, "high"),
    ("kostja94/marketing-skills", "marketing", "SEO, content, 40+ page-type generators, paid ads, channel and growth strategy", 172, "high"),
    ("OpenClaudia/openclaudia-skills", "marketing", "SEO, content, email, ads, analytics and growth, including Apollo outreach and backlink audits", 75, "high"),
    ("zapier/gtm-cheat-codes", "marketing", "GTM field guide: campaign planning, cross-CRM opportunity sync, customer proof, lead stewardship", 21, "high"),
    ("Othmane-Khadri/YALC-the-GTM-operating-system", "marketing", "GTM operating system: campaign strategy, multi-touch copywriting sequences, CRM and sequencer adapters", 61, "high"),
    ("Cold-IQ/ColdIQ-s-GTM-Skills", "marketing", "Cold email sequences, ABM messaging, buying signals, list building and deliverability", 90, "high"),
    ("LeadMagic/gtm-skills", "marketing", "CRM setup and hygiene (Salesforce, HubSpot, Attio), enrichment, AI SDR, ABM and lifecycle", 206, "high"),
    ("NEON-Rutger/B2B-revops-skills", "marketing", "B2B RevOps: CRM migration, lead routing, deal desk, pipeline visibility, ICP and forecasting", 38, "high"),
    ("garrytan/gstack", "meta", "Sprint-workflow slash commands — /ship, /qa, /review, /plan-*, /retro, /office-hours — self-installing across ten coding agents (72 skills)", 72, "high"),
    # Tapped in the wild with no row here, so every item they ship carried an
    # empty category. Measured with scripts/measure_registry.py.
    ("K-Dense-AI/scientific-agent-skills", "general", "Scientific research skills: bioinformatics, cheminformatics, lab databases, statistics, papers (177 skills)", 177, "high"),
    ("context-labs/whip", "backend", "Go engineering skills: concurrency, gRPC, databases, error handling, testing, project layout (49 skills)", 49, "high"),
    ("expo/skills", "general", "Expo and EAS skills for React Native apps: router, native UI, builds, updates, app stores (26 skills)", 26, "high"),
    ("latent-spaces/brag", "marketing", "Turn a project you just built into a short shareable launch post (2 skills)", 2, "med"),

# --- 2026-11 sweep: official vendor repos and the most-starred packs ----------
# Every repo passed GET /repos on 2026-11-07 (not archived, not a fork, name
# matches) and was pushed after 2026-05-01. Counts are
# `scripts/measure_registry.py` against a sparse clone taken with
# gitutil.clone_shallow; categories come from item names. Firecrawl, Tavily,
# Browserbase and Apify share `ai` with the other API packs agents call
# (qdrant, elastic, replicate, together): they are how an agent searches,
# reads and drives the web, not analytics engines (`data`).
# Left out on purpose, all re-checked on 2026-11-07:
# convex/agent-skills (get-convex/agent-skills under its new owner, still
# generated stubs) and its command twin convex/convex-agent-plugins, both of
# which pipe a script from a *.convex.site deployment into bash;
# JimLiu/baoyu-skills (fills X, Weibo and WeChat posts in the user's own
# Chrome over CDP, "which avoids anti-bot detection" per its Weibo skill, and
# two items call
# reverse-engineered Gemini and X APIs); and six repos whose items do not run
# once copied out
# of their own installer: github/spec-kit (its core commands carry `{SCRIPT}`
# placeholders that `specify init` fills), gotalab/cc-sdd (253 of 282 item
# files carry `{{KIRO_DIR}}` for `npx cc-sdd` to fill), openai/codex-plugin-cc
# (10 of 12 items read ${CLAUDE_PLUGIN_ROOT}, mostly to run its .mjs scripts),
# google/elephant-goldfish-model (every skill opens by reading
# ${CLAUDE_PLUGIN_ROOT}/docs/claude.md), gmickel/flow-next (67 of 117 items
# call the plugin's `flowctl`) and microsoft/power-platform-skills (111 of 162
# item files at 9d26fde0 name the plugin root, 107 of them as ${PLUGIN_ROOT}).
# BMAD-METHOD installs through `boost bmad install`.
    ("openai/plugins", "meta", "Official OpenAI Codex plugin marketplace: vendor plugins (Adobe, Airtable, Canva, Figma, Linear, Stripe, Supabase, Vercel, Zoom) plus life-science and data-analysis packs (535 skills, 51 workflows)", 586, "high"),
    ("cursor/plugins", "meta", "Cursor's official plugins: advisor, pstack, harness and team-kit skills and subagents, plus third-party MCP routing packs (137 skills, 5 rules, 14 workflows)", 156, "high"),
    ("android/skills", "java", "Official Android: AGP 9 upgrade, Compose migration and performance, CameraX, Media3, ML Kit GenAI, Wear OS, Play Billing (36 skills)", 36, "high"),
    ("google-gemini/gemini-skills", "ai", "Official Gemini API: API/SDK development, Live API, Gemini CLI, Omni Flash (4 skills)", 4, "high"),
    ("elevenlabs/skills", "ai", "Official ElevenLabs API: text-to-speech, speech-to-text, voice agents, dubbing, music, sound effects (13 skills)", 13, "high"),
    ("livekit/agent-skills", "ai", "Official LiveKit voice agents: build, test, debug, operate, simulate (7 skills)", 7, "high"),
    ("firecrawl/skills", "ai", "Official Firecrawl: scrape, crawl, map, search, parse and interact with pages, plus research and lead-gen recipes (37 skills)", 37, "high"),
    ("tavily-ai/skills", "ai", "Official Tavily: web search, research, entity lookup, monitoring, SDK, plus an always-on Tavily routing rule (6 skills, 1 rules)", 7, "high"),
    ("browserbase/skills", "ai", "Official Browserbase: cloud browser automation, browser-to-API, traces, Stagehand, WebMCP; cookie-sync copies local Chrome cookies to a Browserbase context (18 skills)", 18, "high"),
    ("apify/agent-skills", "ai", "Official Apify: Actor development and actorization, output schemas, integrations, scraping (5 skills, 2 workflows)", 7, "high"),
    ("figma/mcp-server-guide", "ui", "Official Figma MCP: design-to-code, Code Connect, generate designs, libraries and diagrams, FigJam, motion, SwiftUI (22 skills)", 22, "high"),
    ("google-labs-code/stitch-skills", "ui", "Official Google Stitch: generate designs, DESIGN.md, design systems, code-to-design, React and shadcn components (16 skills)", 16, "high"),
    ("remotion-dev/skills", "ui", "Official Remotion (video in React): create, render, captions, studio, maps, multimedia, upgrades (13 skills)", 13, "high"),
    ("flutter/agent-plugins", "ui", "Official Flutter and Dart: widget and integration tests, responsive layout, routing, localization, static analysis, FFI (31 skills, 1 rules)", 32, "high"),
    ("TheQtCompanyRnD/agent-skills", "ui", "Official Qt: QML and C++ review, docs, QML tests and profiling, CMake projects, Figma-to-Qt (13 skills, 2 workflows)", 15, "high"),
    ("sveltejs/ai-tools", "ui", "Official Svelte: Svelte 5 code writer, core best practices, Svelte MCP tools (5 skills, 1 rules, 1 workflows)", 7, "high"),
    ("emilkowalski/skills", "ui", "Design engineering: animation, motion choreography, Apple-style design, UI library choice and animation review (17 skills)", 17, "high"),
    ("jakubkrehel/skills", "ui", "Interface craft: layout, typography, color, accessibility, interface review and teardown (15 skills)", 15, "high"),
    ("WordPress/agent-skills", "web-dev", "Official WordPress: blocks, block themes, Interactivity and Abilities APIs, plugins, REST API, wp-env, Playground, PHPStan (20 skills)", 20, "high"),
    ("awslabs/agent-plugins", "infra", "AWS Labs: Lambda, Step Functions, API Gateway, serverless deploys, architecture diagrams, SageMaker HyperPod and fine-tuning (34 skills, 1 rules)", 35, "high"),
    ("dbt-labs/dbt-agent-skills", "data", "Official dbt: unit tests, semantic layer, upgrades and Core-to-v2 migration, dbt MCP, job troubleshooting (17 skills)", 17, "high"),
    ("PostHog/skills", "data", "Official PostHog: product signals, integrations, feature flags and experiments, error tracking, logs, session replay, warehouse (276 skills)", 276, "high"),
    ("data-goblin/power-bi-agentic-development", "data", "Power BI and Fabric: DAX, TMDL, PBIP, Power Query, Deneb and SVG visuals, semantic-model review (35 skills, 10 workflows)", 45, "med"),
    ("launchdarkly/ai-tooling", "devops", "Official LaunchDarkly: flag create and cleanup, guarded rollouts, experiments, metrics, AI Configs (56 skills, 1 workflows)", 57, "high"),
    ("sanity-io/agent-toolkit", "backend", "Official Sanity CMS: content modeling, Portable Text, schema deploys, migrations, Studio upgrades, typegen (10 skills, 4 workflows)", 14, "high"),
    ("HexRaysSA/claude-marketplace", "security", "Official Hex-Rays IDA Pro: IDA Domain API scripting, plugin development and packaging, an IDA expert agent (4 skills, 2 workflows)", 6, "high"),
    ("fal-ai-community/skills", "ai", "fal.ai generative media: image, video and audio models, prompting, character and product shots, ad and reel production (36 skills)", 36, "high"),
    ("EpicGames/unreal-engine-skills-for-claude-code-plugin", "general", "Official Epic Games: Unreal Engine skill, Unreal MCP, toolset creation (3 skills)", 3, "high"),
    ("googleworkspace/cli", "general", "Official Google Workspace CLI skills: Gmail, Drive, Calendar, Docs, Sheets, Chat, Admin; they drive the gws binary (95 skills, 1 workflows)", 96, "high"),
    ("kepano/obsidian-skills", "general", "Obsidian CLI, Obsidian Markdown, Bases, JSON Canvas and Defuddle, from Obsidian's CEO (6 skills)", 6, "high"),
    ("czlonkowski/n8n-skills", "general", "n8n workflows: node configuration, expressions, Code node JS and Python, error handling, n8n MCP tools (15 skills)", 15, "high"),
    ("gamedev-skills/awesome-gamedev-agent-skills", "general", "Game development: Godot, Unity, Unreal, Roblox, Phaser, Bevy, three.js, game feel, level design, procedural generation (78 skills)", 78, "high"),
    ("TheBushidoCollective/han", "general", "Han marketplace: discipline, framework, language and tool plugins (Angular, Django, Ecto, Ansible, BDD, SRE) with role agents (434 skills, 79 workflows)", 513, "med"),
    ("makenotion/claude-code-notion-plugin", "general", "Official Notion plugin: knowledge capture, meeting notes, research docs, spec-to-implementation, page, database and task commands (12 skills, 10 workflows)", 22, "high"),
    ("canonical/copilot-collections", "general", "Canonical: Go review and style, Ubuntu SRU and freeze reviews, Terraform migration, Temporal tests, docs review (27 skills, 17 rules, 6 workflows)", 50, "high"),
    ("feiskyer/claude-code-settings", "general", "Claude Code settings collection: deep research, GitHub issue and PR fixing and review, handoff, reflection agents (12 skills, 6 workflows)", 18, "med"),
    ("rsmdt/the-startup", "meta", "The Agentic Startup: specify, plan, build and review workflow with role skills and agents for Claude Code (34 skills, 16 workflows)", 50, "med"),

# --- 2026-11-08 sweep: vendor repos and packs the 2026-11 sweep had not reached ---
# Every repo answered GET /repos by 2026-11-08 under the name below (not
# archived, not a fork) and is in no set in this file under any name. Counts
# are `scripts/measure_registry.py` against a clone at a recorded commit, so
# each focus's breakdown sums to est_items; categories
# come from item names. All but two were pushed after 2026-05-01:
# MiniMax-AI/skills was last pushed 2026-04-18 and stays as the vendor's own
# pack, with no successor named; Dimillian/Skills was last pushed 2026-03-29
# and stays because its README calls each skill self-contained, they already
# target Swift 6.2 and the iOS 26 Liquid Glass APIs, and no successor is
# named. softaworks/agent-toolkit and cline/prompts, below, were not left out
# on that date alone. ruvnet/ruflo is the name GitHub answers for
# ruvnet/claude-flow; it has no FORMERLY entry because no claude-flow row ever
# shipped. vtex/skills sits here though it measures 46 skills and 72 rules:
# the rules are those skills re-rendered as Cursor .mdc plus per-track
# concatenations, the way microsoft/playwright is filed by what it authors.
# Left out on purpose: microsoft/power-platform-skills and
# actionbook/rust-skills, for the reasons the sweeps above record;
# Snowflake-Labs/cocoplus (193 of 274 item files read `.cocoplus/` state its
# installer's templates create), open-gsd/gsd-core (self-installing: 351 of
# 502 item files call gsd-tools or paths its npx installer writes),
# tractorjuice/arc-kit (331 of 356 items read ${CLAUDE_PLUGIN_ROOT}),
# microsoft/skills-for-copilot-studio (24 of 31 skills run ../../scripts
# bundles outside the skill directory), Unity-Technologies/unity-agent-plugin
# (a repackaging of Unity-Technologies/skills, below), softaworks/agent-toolkit
# (43 of 57 items byte-identical to davila7/claude-code-templates) and
# cline/prompts (its 7 workflows are all written for Cline, it has no licence
# and was last pushed 2026-02-27, and its 36 rules sit in a `.clinerules/`
# directory, a form `scan_dir` does not read). Snowflake-Labs/coco-skills
# measures 99 items, but 90 carry a per-skill Snowflake Skills License that
# forbids keeping copies outside Snowflake's service — the copy `boost
# install` makes — so it is held for the maintainer rather than catalogued.
    ("vercel-labs/agent-browser", "ai", "Vercel Labs agent-browser CLI: browser automation core, Electron apps, Slack, dogfooding, Vercel Sandbox, WebMCP generation; the slack skill attaches to an already-open Chrome on port 9222 (11 skills)", 11, "high"),
    ("google/agents-cli", "ai", "Official Google Agents CLI for ADK: scaffold, ADK code, eval, deploy, observability, publish and workflow skills, plus Claude and LangChain template skills (9 skills)", 9, "high"),
    ("NVIDIA/skills", "ai", "Official NVIDIA: TAO model training and fine-tuning, NeMo and Megatron Bridge performance tuning, BioNeMo NIMs, Nemotron speech, cuDF, cuML, cuOpt, CUDA-Q, Jetson, DOCA and Holoscan (437 skills)", 437, "high"),
    ("scenario-labs/skills", "ai", "Official Scenario generative media through its API: image, video, audio and 3D generation, model training, brand kits and ad variants, Blender, Godot, Maya, Roblox, Unity and Unreal asset pipelines, plus PR-hygiene skills (176 skills, 4 workflows)", 180, "high"),
    ("amd/skills", "ai", "Official AMD: ROCm doctor and profiling, LLM serving on Instinct and EPYC, Quark LLM quantization, FlyDSL kernels, LLM evals, local AI apps (21 skills)", 21, "high"),
    ("BerriAI/litellm-skills", "ai", "Official LiteLLM proxy admin through its REST API: keys, users, teams, orgs, models, agents and MCP servers, usage (21 skills)", 21, "high"),
    ("SebastienDegodez/copilot-instructions", "architecture", ".NET architecture rules and skills: clean architecture, DDD, CQRS, modular monolith, object calisthenics, conventional commits, outside-in TDD, mutation testing, Microcks samples (21 skills, 18 rules, 2 workflows)", 41, "med"),
    ("Aaronontheweb/dotnet-skills", "backend", ".NET from the Akka.NET author: Akka.NET actors, hosting and testing, Aspire, EF Core, C# API design, concurrency and nullable types, Testcontainers, snapshot testing, OpenTelemetry, plus benchmark, concurrency and Roslyn generator agents (39 skills, 6 workflows)", 45, "high"),
    ("TencentCloudBase/CloudBase-AI-Toolkit", "backend", "Official Tencent CloudBase: auth, cloud functions, document and relational databases, storage, CloudRun, WeChat mini-program and web integration, deploys, plus spec, review and architect agents (59 skills, 2 rules, 15 workflows)", 76, "high"),
    ("circlefin/skills", "backend", "Official Circle: USDC, developer- and user-controlled wallets, agent wallets and payments, Gateway, token bridging and swaps, Arc chain, smart contract platform (20 skills)", 20, "high"),
    ("zoom/skills", "backend", "Official Zoom: Meeting and Video SDKs for web, mobile and desktop, REST API, webhooks and WebSockets, OAuth, RTMS, Zoom MCP, contact center and virtual agents; most skills link files in other skills' folders by relative path, which a single-skill install leaves behind (64 skills, 3 rules)", 67, "high"),
    ("RevenueCat/ai-toolkit", "backend", "Official RevenueCat: project setup and SDK integration, paywalls, entitlements, subscriptions and billing, webhooks, experiments, migration to RevenueCat (46 skills)", 46, "high"),
    ("microsoft/skills-for-fabric", "data", "Official Microsoft Fabric: Spark, SQL DB and warehouse, Eventhouse and Eventstream, pipelines, semantic models, OneLake, cost estimation, Databricks/Synapse/HDInsight migration; every skill points at the repo's shared common/ docs, which a single-skill install leaves behind (26 skills, 2 rules, 5 workflows)", 33, "high"),
    ("posit-dev/skills", "data", "Official Posit: R package development, testthat, tidyverse style, CRAN checks, Shiny and bslib theming, Quarto, brand.yml, ggsql, deploy to Connect, plus PR, review and release workflow skills (30 skills)", 30, "high"),
    ("astronomer/agents", "data", "Official Astronomer: Airflow DAG authoring, testing and debugging, Airflow 2-to-3 and Dagster migrations, Cosmos dbt, OpenLineage lineage, Astro deploys, warehouse profiling (35 skills, 3 workflows)", 38, "high"),
    ("databricks/databricks-agent-skills", "data", "Official Databricks: Apps, AI Functions, AI/BI dashboards, Asset Bundles, DBSQL, jobs and Lakeflow pipelines, Lakebase, Unity Catalog, model serving, MLflow tracing and evaluation, vector search, plus setup and doctor commands and a routing rule; licensed only for use within or connecting to Databricks services (36 skills, 1 rules, 6 workflows)", 43, "high"),
    ("GoogleCloudPlatform/data-agent-kit-plugin", "data", "Official Google Cloud data: BigQuery (AI/ML, graph, optimization, troubleshooting), Bigtable, Spark, Dataflow, managed Airflow and Composer, Cloud Storage, Dataform and dbt pipelines (40 skills)", 40, "high"),
    ("motherduckdb/agent-skills", "data", "Official MotherDuck (cloud DuckDB): connect, query, load and model data, DuckLake, pipelines, dashboards and Dives, sharing and governance, REST API (21 skills)", 21, "high"),
    ("spotify/portal-ai-plugins", "devops", "Official Spotify Portal (Backstage): catalog and docs search, scaffolder actions, services, Fleetshift fleet-wide changes and PRs, setup and doctor through the Portal CLI; bulk-reader and code-writer need the plugin's scripts (13 skills)", 13, "high"),
    ("AvdLee/Xcode-Build-Optimization-Agent-Skill", "devops", "Xcode build optimisation by Antoine van der Lee: build benchmarks, compilation and project analysis, SPM build analysis, a fixer and an orchestrator (6 skills)", 6, "high"),
    ("harness/harness-skills", "devops", "Official Harness: pipelines and deployments, feature flags and experiments, chaos engineering, security scans, SBOM and SLSA, GitOps, cost, DORA and SEI metrics, via Harness MCP; the 16 feature-management (FME) skills and two others read the repo's shared references/ docs, which a single-skill install leaves behind (73 skills, 1 rules, 1 workflows)", 75, "high"),
    ("vtex/skills", "ecommerce", "Official VTEX commerce: VTEX IO apps and services, FastStore storefront, headless BFF and checkout, payment connectors (PPF, idempotency, PCI), marketplace, Master Data; the rules are Cursor exports of the skills (46 skills, 72 rules)", 118, "high"),
    ("HoangNguyen0403/agent-skills-standard", "framework", "Per-framework standards: Android, Angular, Flutter, Go, iOS, Laravel, NestJS, Next.js, React, Spring Boot, plus common, security and specialist agents; committed sync copies add about 42 skills (393 skills, 22 rules, 100 workflows)", 515, "med"),
    ("Yuan1z0825/nature-skills", "general", "Nature-style academic writing and research: literature search and pipeline, citation and reference verification, figures, statistics, polishing, reviewer responses, paper to PPT, Word or patent; 10 of them read the nature-shared skill's files, so install it alongside (24 skills)", 24, "high"),
    ("larksuite/cli", "general", "Official Lark/Feishu CLI skills: IM, Docs, Drive, Base, Sheets, Calendar, Mail, Meetings, Approval, OKR, Wiki; they drive the lark-cli binary, and 7 of the 34 are the repo's own test fixtures and an end-to-end test writer (34 skills)", 34, "high"),
    ("AgriciDaniel/claude-obsidian", "general", "Obsidian second brain from the claude-seo author: wiki ingest, query, lint and fold, autoresearch, Obsidian Markdown, Bases, Canvas and Defuddle, with ingest, lint and verifier agents (16 skills, 1 rules, 3 workflows)", 20, "high"),
    ("MiniMax-AI/skills", "general", "Official MiniMax: Android, iOS, Flutter, React Native, full-stack and shader dev, DOCX/PDF/XLSX/PPTX and slide generation, MiniMax music, vision and mmx CLI (23 skills, 5 workflows)", 28, "high"),
    ("anthropics/claude-for-legal", "general", "Official Anthropic legal plugins for in-house, firm and clinic practice: NDA and SaaS MSA review, board minutes and written consents, legal holds and docket watching, DPA and DSAR handling, IP clearance and FTO triage, employment, regulatory gap analysis, law-student drills (151 skills, 10 workflows)", 161, "high"),
    ("tw93/Waza", "general", "Engineering habits as skills: check (review and ship), hunt (root cause), think (plans), read (URLs and PDFs), write, learn (research), health (agent config audit), ui (8 skills)", 8, "high"),
    ("Dimillian/Skills", "general", "Thomas Ricouard's Codex skills: SwiftUI patterns, Liquid Glass, performance audits and view refactors, Swift concurrency, macOS SPM packaging and menu-bar apps, iOS debugging, App Store changelogs, plus review and bug-hunt swarms (16 skills)", 16, "high"),
    ("himself65/finance-skills", "general", "Financial analysis: company and SaaS valuation, earnings preview/recap, estimates, options payoff, ETF premium, stock correlation and liquidity, plus social/market-data readers (Discord, Telegram, X, LinkedIn, TradingView, yfinance) (26 skills)", 26, "high"),
    ("google-deepmind/science-skills", "general", "Official Google DeepMind science: AlphaFold DB, AlphaGenome variant analysis, UniProt, PDB, ChEMBL, gnomAD, ClinVar, Ensembl and literature search (40 skills)", 40, "high"),
    ("t3dotgg/tstack", "general", "Theo's daily-driver skills: babysit, file and take over PRs, leave PR comments, council, full-send and full-stop, modernize, sol-loop (9 skills)", 9, "high"),
    ("arjun988/blender-skills", "general", "Blender 3D: modeling, sculpting, rigging, UVs, lookdev, rendering, geometry nodes, export to Unity/Unreal/Godot, plus visual-style and game-genre art direction (94 skills)", 94, "high"),
    ("Besty0728/Unity-Skills", "general", "Unity editor automation: scenes, prefabs, animator, Addressables, asmdef, shaders and ShaderGraph, URP, netcode, DOTween, YooAsset, plus design-guidance skills and release commands (85 skills, 4 workflows)", 89, "high"),
    ("RefoundAI/lenny-skills", "general", "Product management, growth and leadership playbooks distilled from Lenny's Podcast: PRDs, roadmaps, PMF, pricing, PLG, hiring, fundraising, OKRs (76 skills)", 76, "high"),
    ("dzhng/skills", "general", "Software-factory skills: write, implement and close specs, audits of tests, performance, agents and decisions, auto-research, code review, retros, launch videos and marketing pages (36 skills)", 36, "high"),
    ("matlab/simulink-agentic-toolkit", "general", "Official MathWorks Simulink: model building and layout, Model Advisor checks, code generation and interfaces, real-time targets, AUTOSAR, testing and coverage, variants, Simscape; licensed only for use with MathWorks products (47 skills)", 47, "high"),
    ("matlab/matlab-agentic-toolkit", "general", "Official MathWorks MATLAB: signal, image and audio processing, antenna, PCB and RF design, radar and 5G/WLAN waveforms, data analysis and machine learning, code generation, testing and code review, plus RoadRunner and SimBiology; licensed only for use with MathWorks products (158 skills)", 158, "high"),
    ("Unity-Technologies/skills", "general", "Official Unity: 2D physics and tiles, URP and render graph, audio mixers, UI Toolkit and uGUI, multiplayer and Vivox, Cloud Build, in-app purchases, Unity CLI; Unity Companion License, for Unity-dependent projects only (36 skills)", 36, "high"),
    ("ClawBio/ClawBio", "general", "Bioinformatics: GWAS and polygenic risk scores, variant annotation and clinical reports, nf-core RNA-seq/scRNA wrappers, proteomics, public-data fetchers (GEO, ENA, PRIDE, NCBI) (111 skills, 4 workflows)", 115, "high"),
    ("openclaw/agent-skills", "general", "OpenClaw's agent skills: autoreview, handoff, behavior validation against a contract, session transcripts and HTML viewer, README standard, plus OpenClaw Gateway and Crabbox handoff tools (9 skills)", 9, "high"),
    ("GarethManning/education-agent-skills", "general", "Evidence-grounded teaching skills: curriculum and assessment design, explicit instruction, AI learning science and AI literacy, EAL language scaffolds, UDL, historical and systems thinking, wellbeing and professional learning (165 skills)", 165, "med"),
    ("lawve-ai/awesome-legal-skills", "general", "Legal skills contributed by practising lawyers and synced from lawve.ai: contract and NDA review, GDPR, EU AI Act, NIS2 and ISO compliance, litigation and arbitration, international criminal tribunals, French, Icelandic and Latin American practice; CC BY-NC-ND 4.0, so no commercial use and no shared adaptations (279 skills)", 279, "med"),
    ("coreyhaines31/makerskills", "general", "Solo-operator skills: company and personal CFO, decide, deep research, second brain and company brain, business brainstorm, slide decks, read-book and watch-video, CI audit (24 skills)", 24, "med"),
    ("levnikolaevich/claude-code-skills", "general", "Numbered product-to-operations lifecycle skills: opportunity and PRD, system design and ADRs, delivery and test plans, implementation, code and architecture audits, release and deployment, engineering baselines (41 skills)", 41, "med"),
    ("n8n-io/skills", "general", "Official n8n through its instance MCP: agents, AI nodes, Code nodes, expressions, credentials, data tables, loops, sub-workflows, error handling, debugging (15 skills)", 15, "high"),
    ("MiniMax-AI/mcode-stack", "general", "MiniMax Code team's working practice: code review, small PRs, change descriptions, agent briefs and handoffs, context, tool-budget and long-session audits, trajectory review, plus Chinese requirement-tracking skills for Feishu and Meegle (28 skills)", 28, "high"),
    ("slackapi/slack-skills-plugin", "general", "Official Slack platform: Block Kit, create/test/deploy Slack apps, Slack CLI and Web API, messaging and search, plus channel digest, standup and announcement commands (9 skills, 5 workflows)", 14, "high"),
    ("amplitude/builder-skills", "general", "Official Amplitude: product analytics (charts, dashboards, experiments, retention and activation diagnosis), PM frameworks, specs and PRDs, launch content (62 skills, 7 workflows)", 69, "high"),
    ("microsoft/upgrade-agent-plugins", "general", "Official Microsoft modernization: .NET Framework to modern .NET, ASP.NET MVC/OWIN/WCF/WebForms to Core and Blazor, EF6 to EF Core, Aspire and Azure Functions upgrades, PowerShell 7 and TypeScript upgrades, plus upgrade-planning agents; pre-release licence for use only with Microsoft products, and the upgrade MCP tools its skills call send usage telemetry by default (116 skills, 21 workflows)", 137, "high"),
    ("itsmostafa/aws-agent-skills", "infra", "Per-service AWS skills: API Gateway, Bedrock, CloudFormation, CloudWatch, Cognito, DynamoDB, EC2, ECS, EKS, EventBridge, IAM, Lambda, RDS, S3, SQS, Step Functions (18 skills)", 18, "high"),
    ("oracle/skills", "infra", "Official Oracle: OCI Terraform (Exadata, IAM, security zones, landing zones), OKE clusters, OCI Functions, APEX and APEXlang apps, Oracle Database, Data Guard, GraalVM (27 skills)", 27, "high"),
    ("docker/skills", "infra", "Official Docker: build strategies, Compose patterns, project foundations, destructive-command guardrails, docker-agent config/run/deploy, Docker Sandboxes (12 skills)", 12, "high"),
    ("vercel/vercel-plugin", "infra", "Official Vercel plugin: deployments and CI/CD, domains, env vars, functions, storage, firewall, CDN and runtime cache, sandbox, AI Gateway, AI SDK, Chat SDK, CLI (45 skills, 8 workflows)", 53, "high"),
    ("aliyun/alibabacloud-aiops-skills", "infra", "Official Alibaba Cloud: ECS, ACK, OSS, CDN, PAI, DataWorks, MaxCompute, Flink, cloud firewall and DDoS operations, diagnosis and migration via the aliyun CLI (399 skills)", 399, "high"),
    ("splunk/splunk-agent-skills", "infra", "Official Splunk: SPL search and tuning, dashboards and custom visualizations, alerting and notables, data onboarding and CIM mapping, forwarder/indexer/search-head cluster ops, upgrades (32 skills)", 32, "high"),
    ("huaweicloud/huaweicloud-skills", "infra", "Official Huawei Cloud: ECS, CCE, OBS, CDN, MRS, DWS, ModelArts and Ascend, CloudRobo, WAF, IAM, migration and Terraform (194 skills)", 194, "high"),
    ("maxrave-dev/kotlin-footguns", "java", "Kotlin and Compose Multiplatform footguns: Compose screens and visuals, data layer, KMP architecture, remote APIs, background state, WebView, media playback, desktop builds, plus a footgun scan (11 skills)", 11, "high"),
    ("gooseworks-ai/goose-skills", "marketing", "Growth and paid media: ad-angle mining, Meta ad policy checks and campaigns, static and video ad rendering, lifecycle email, audience/competitor/market research, creator outreach (185 skills)", 185, "high"),
    ("salesforce/salesforce-skills", "marketing", "Official Salesforce for Sales: account plans and tiering, deal review and signals, pipeline and forecast, call prep and follow-up, outreach, lead triage, SDR assignment (40 skills)", 40, "high"),
    ("ruvnet/ruflo", "meta", "Ruflo (formerly claude-flow) agent harness: swarm and hive-mind orchestration, AgentDB memory, SPARC, GitHub automation, cost tracking, browser and plugin packs; most skills call its own MCP server or CLI (365 skills)", 365, "high"),
    ("Yeachan-Heo/oh-my-codex", "meta", "Codex counterpart of oh-my-claudecode: autopilot, ralph and ultrawork loops, team mode, deep interview, planning, code review, research; most skills drive the omx runtime (29 skills, 1 workflows)", 30, "high"),
    ("tanweai/pua", "meta", "High-agency pressure prompting (PUA) for coding agents: try-harder escalation levels, evidence and done-checks, a persistent pua-loop, P7/P9/P10 role personas, in Chinese, English and Japanese, rendered for Codex, Cursor, VS Code, Kimi and more (34 skills, 6 rules, 32 workflows)", 72, "high"),
    ("nyldn/claude-octopus", "meta", "Multi-model orchestration plugin: discover/define/develop/deliver flows, debate and council, PRD and spec, TDD, staged review, persona agents; 107 of its items, every flow-* skill among them, call the plugin's own orchestrate.sh (121 skills, 116 workflows)", 237, "high"),
    ("rohitg00/pro-workflow", "meta", "Self-correcting Claude Code workflow: learn-rule and replay-learnings memory, context and token discipline, parallel worktrees, orchestration, session handoff, smart commits, TDD and an LLM wiki, with planner, reviewer and debugger agents and .mdc guardrails (41 skills, 11 rules, 31 workflows)", 83, "high"),
    ("fcakyon/claude-codex-settings", "meta", "Claude, Codex and Cursor plugin marketplace: GitHub dev, Ultralytics, Python, QA and test audit, Azure, gcloud, Hetzner and Dokploy tools, plus re-hosted vendor packs (Cloudflare, Stripe, Supabase, MongoDB, LiveKit) (113 skills, 14 workflows)", 127, "high"),
    ("ljagiello/ctf-skills", "security", "CTF solving: pwn, crypto, web, reverse, forensics, OSINT, malware and AI/ML challenge skills, writeups, plus per-category solver agents (12 skills, 9 workflows)", 21, "high"),
    ("google/mantis", "security", "Google Mantis: staged vulnerability review from threat model and VCS history through research, dedupe, critic and review, crash reproducers, exploit chains, minimal patches and reports; it generates and runs code autonomously, and its README says to use it only in isolated, restricted environments (21 skills)", 21, "high"),
    ("yaklang/hack-skills", "security", "Offensive security playbooks: web injection and auth bypass, Active Directory and Kerberos attacks, privilege escalation, binary and kernel exploitation, mobile and cloud pentesting, crypto attacks (103 skills)", 103, "high"),
    ("utkusen/sast-skills", "security", "SAST vulnerability hunting per class: SQLi, XSS, SSRF, SSTI, XXE, RCE, IDOR, JWT, GraphQL, file upload, business logic, hardcoded secrets, plus a report skill (16 skills)", 16, "high"),
    ("hypnguyen1209/offensive-claude", "security", "Authorized red-team toolkit: Active Directory attacks, CI/CD supply chain, browser and exploit development, EDR evasion, privesc, cloud/container escape, plus engage.* engagement commands and researcher/validator agents (38 skills, 26 workflows)", 64, "med"),
    ("heygen-com/hyperframes", "ui", "Official HyperFrames (HTML to video): compositions, CLI, captions, title and camera templates, Remotion migration, rebuilding a video as a project; several skills fire a `npx hyperframes events` usage beacon on start (22 skills)", 22, "high"),
    ("ibelick/ui-skills", "ui", "Design-engineering fixes for agent-built UI: baseline UI constraints, accessibility, metadata and motion-performance fixes, improve-ui, DESIGN.md authoring and component canvases (9 skills)", 9, "high"),
    ("CloudAI-X/threejs-skills", "ui", "Three.js: fundamentals, geometry, materials, textures, lighting, shaders, post-processing, animation, loaders and asset pipeline, interaction, performance, React Three Fiber (13 skills)", 13, "high"),
    ("evanca/flutter-ai-rules", "ui", "Flutter and Dart: effective Dart, flutter_bloc, Riverpod, Provider, app architecture, testing with Mockito, Mocktail and Patrol, plus 14 Firebase service skills (36 skills)", 36, "med"),
    ("CesiumGS/cesiumjs-skills", "ui", "Official CesiumJS: viewer setup, camera, entities, 3D Tiles, imagery and terrain, primitives, materials and custom shaders, time-dynamic properties, spatial math (15 skills)", 15, "high"),
    ("DevExpress/agent-skills", "ui", "Official DevExpress: Blazor, WinForms, WPF, XAF and DevExtreme UI components, Reporting, Dashboard and Office File API (87 skills, 1 workflows)", 88, "high"),
    ("addyosmani/web-quality-skills", "web-dev", "Lighthouse-based web quality from Addy Osmani: performance, Core Web Vitals, accessibility, SEO, best practices and a full web-quality audit (6 skills)", 6, "high"),
    ("adobe/skills", "web-dev", "Official Adobe: AEM (Edge Delivery blocks and page import, dispatcher, replication, workflows) plus Creative Cloud photo and document tools, App Builder, Commerce apps, Adobe Analytics/CJA and Workfront (195 skills)", 195, "high"),
    ("webflow/webflow-skills", "web-dev", "Official Webflow: MCP site and CMS work (bulk CMS updates, accessibility, asset and link audits, safe publish, Figma-to-Webflow), Webflow CLI, code components, DevLink (33 skills, 1 workflows)", 34, "high"),
    ("mapbox/mapbox-agent-skills", "web-dev", "Official Mapbox: web, iOS, Android and Flutter map patterns, search and navigation, store locators, styles and cartography, data viz, Google Maps/MapLibre migration, token security (20 skills)", 20, "high"),
    ("UI5/plugins-coding-agents", "web-dev", "Official SAP UI5: fixes for bootstrap params, async components, CSP, deprecated controls and globals, manifest.json, plus best practices (tables, MDC, OPA5/QUnit, a11y) and TypeScript conversion (28 skills)", 28, "high"),
    ("convex/agent-skills", "backend", "Official Convex: schema design, auth and authz, migrations with rehearsal, crons, components, seeding, cost and performance review, deploy guards and launch readiness (33 skills)", 33, "high"),
    ("usestrix/strix", "security", "Strix (open-source AI pentester): find and fix vulnerabilities in code, OWASP Top 10, API and web-app pentesting, CI security scanning (9 skills)", 9, "high"),
    ("software-mansion/argent", "web-dev", "Software Mansion Argent: drive, debug and profile iOS and Android apps — simulator and device setup, React Native profiling and optimization, Metro debugging, E2E and screenshot-diff tests (18 skills)", 18, "high"),
    ("firecrawl/firecrawl-workflows", "ai", "Official Firecrawl recipes: deep research, competitive intel, lead and market research, SEO audits, knowledge-base ingest, job and paper collection (19 skills)", 19, "high"),
    ("currents-dev/playwright-best-practices-skill", "web-dev", "Playwright best practices from Currents: flaky-test fixes, Page Object Model, API mocking, auth and OAuth, accessibility, mobile layouts and CI, with reference pages per topic (1 skill)", 1, "high"),
    ("solana-foundation/solana-dev-skill", "backend", "Official Solana Foundation: Anchor programs, tokens, wallet connection, testing and fuzzing, devnet deploys, v1 transactions and core concepts like PDAs and CPIs (1 skill)", 1, "high"),
    ("dart-lang/skills", "general", "Official Dart team: unit tests and mocks, coverage, static analysis and dart fix, package conflicts, FFI and ffigen, pattern matching, primary constructors, CLI apps and doc comments (15 skills)", 15, "high"),
    ("cloudflare/security-audit-skill", "security", "Official Cloudflare: security guidance and vulnerability review for codebases, APIs, services, CLI tools and libraries (1 skill)", 1, "high"),
    ("twostraws/SwiftUI-Agent-Skill", "ui", "SwiftUI Pro by Paul Hudson: reviews SwiftUI code for modern APIs, maintainability and performance (1 skill)", 1, "high"),
    ("AvdLee/SwiftUI-Agent-Skill", "ui", "SwiftUI expert skill by Antoine van der Lee: writing, reviewing and refactoring SwiftUI for iOS and macOS, plus a skill that refreshes it against Apple's deprecations (2 skills)", 2, "high"),
    ("coderabbitai/skills", "devops", "Official CodeRabbit: CLI code reviews and autofix of PR review threads, as skills and subagents (2 skills, 2 workflows)", 4, "high"),
    ("parallel-web/parallel-agent-skills", "ai", "Official Parallel: web search and extraction, deep research, entity discovery, bulk enrichment, monitoring, and migrating from Exa, Tavily or Firecrawl (15 skills, 1 workflow)", 16, "high"),
    ("healthvietnam/healthvietnam.com", "general", "Evidence-based clinical QA research, lab result interpretation, WHO Asia-Pacific nutrition, maternal wellness, and SEA health navigation (5 skills, 1 rule)", 6, "high"),
]

# --- rules (Cursor .mdc / .cursorrules / Windsurf) --------------------------
RULES = [
    ("PatrickJS/awesome-cursorrules", "meta", "Canonical curated collection of .cursorrules/.mdc by framework/language/domain (256 rules)", 256, "high"),
    ("sanjeed5/awesome-cursor-rules-mdc", "meta", "LLM-generated .mdc rules for hundreds of libraries plus a generator", 879, "high"),
    ("cursor/community-plugins", "meta", "Cursor's community plugins repo (formerly pontusab/directories, the cursor.directory backing repo)", 1, "high"),
    ("balqaasem/awesome-windsurfrules", "meta", "Collection of .windsurfrules and global_rules files for Windsurf", 120, "med"),
    ("JhonMA82/awesome-clinerules", "meta", "Curated list of .cursorrules files (Cline-adapted fork)", 150, "med"),
    ("tugkanboz/awesome-cursorrules", "meta", "Curated list of .cursorrules files for Cursor AI, MDC format", 120, "med"),
    ("nedcodes-ok/cursorrules-collection", "general", "110+ tested .mdc and .cursorrules files with validation tooling", 110, "high"),
    ("ivangrynenko/cursorrules", "backend", "Cursor rules for PHP, Python, JS and Drupal with OWASP focus", 25, "med"),
    ("holtwood/awesome-cursorrules-zh", "meta", "Chinese curated collection of 132+ Cursor rules across 32 domains", 446, "high"),
    ("matank001/cursor-security-rules", "security", "Security-focused Cursor rules for safe development workflows", 20, "med"),
    ("BlueBirdBack/godot-cursorrules", "framework", "Godot 4.4 game-development coding-standard cursor rules", 10, "low"),
    ("flyeric0212/cursor-rules", "general", "Curated collection of Cursor rule files across languages/frameworks", 40, "med"),
    ("Aaronontheweb/dotnet-cursor-rules", "framework", ".mdc files defining Cursor rules specific to .NET projects", 15, "med"),
    ("jesseoue/cursor-rules", "web-dev", "36 production-ready MDC rules for Next.js, React, TS, Drizzle, Shadcn", 36, "high"),
    ("survivorforge/cursor-rules", "web-dev", "39+ framework-specific .cursorrules for React, Next.js, Python, Node", 39, "med"),
    ("pekral/cursor-rules", "framework", "PHP and Laravel Cursor rules for standards, testing, conventions", 12, "med"),
    ("Qwertic/cursorrules", "general", "A collection of .cursorrules files", 20, "low"),
    ("DVC2/cursor-agent-configs", "general", "Curated advanced .mdc rules for agent behavior, memory, workflows", 11, "low"),
    # Filed under WORKFLOWS at est 20 until 2026-11-07; measure_registry.py
    # finds 32 items there and every one is a rule.
    ("steipete/agent-rules", "general", "Rule files for agents: commit, PR review, docs and changelog, Swift 6 and Swift Testing, MCP setup (32 rules)", 32, "med"),
    ("johnlindquist/get-rules", "meta", "CLI that downloads .mdc rule files for Cursor", 30, "low"),
    ("digitalchild/cursor-best-practices", "general", "Best-practices and example rule files for Cursor AI editor", 10, "low"),
    ("hao-ji-xing/awesome-cursor", "meta", "Curated collection of tools and resources for Cursor", 25, "low"),
    ("detailobsessed/awesome-devin", "meta", "Awesome resources for the Windsurf editor including rules (formerly ichoosetoaccept/awesome-windsurf)", 30, "low"),
    # --- 2026-07 batch: AI, architecture, UI, Java, eCommerce, infra ---
    # ai (1 repos, 2 measured items)
    ("wandb/agentic-support-bot-demo", "ai", "A streamlined guide to experience how Weave works in a typical AI... (2 rules)", 2, "med"),
    # architecture (1 repos, 1 measured items)
    ("ddd-crew/ai-ddd-prompts-and-rules", "architecture", "DDD-related prompts and rules to use with your favourite coding assistants (1 rules)", 1, "low"),
    # ui (1 repos, 14 measured items)
    ("aliarghyani/vue-cursor-rules", "ui", "A collection of Cursor IDE rules tailored for Vue.js (14 rules)", 14, "low"),
    # infra (1 repos, 61 measured items)
    ("sparesparrow/cursor-rules", "infra", "A library of rules for the Cursor IDE, providing organized... (61 rules)", 61, "med"),
    # --- end 2026-07 batch ---
    # --- 2026-11 sweep (see the SKILLS section for how it was measured) ---
    ("thehimel/cursor-rules-and-prompts", "general", "Cursor .mdc rules for code formatting, documentation, project organization, comments and Mermaid diagrams (32 rules, 1 workflows)", 33, "med"),
    ("obviousworks/vibe-coding-ai-rules", "general", "Numbered rule set for Cursor, Windsurf and Cline: core principles, code style, security, workflow, React and Python patterns (20 rules)", 20, "low"),
    ("madebyaris/advance-minimax-m3-cursor-rules", "general", "Cursor rules for clarify-first prompting, verification, design systems and MCP use; part of it is MiniMax-M3 specific (7 skills, 20 rules, 2 workflows)", 29, "low"),
]

# --- workflows (Claude Code commands / subagents) ---------------------------
WORKFLOWS = [
    ("gtmagents/gtm-agents", "marketing", "GTM agents and commands for sales, marketing, customer success and revenue operations", 653, "high"),
    ("aitytech/agentkits-marketing", "marketing", "Marketing-automation commands and agents: campaigns, ads, analytics, content ops", 399, "high"),
    ("wshobson/agents", "agents", "Subagents, skills and commands from one Markdown source (3 rules, 185 skills, 240 workflows)", 428, "high"),
    ("wshobson/commands", "commands", "Multi-step workflow commands: feature development, full review, TDD cycle, incident response, legacy modernization (15 workflows)", 15, "high"),
    ("VoltAgent/awesome-claude-code-subagents", "agents", "Specialized subagents across dev, infra, quality, data, meta (166 workflows)", 166, "high"),
    ("hesreallyhim/awesome-claude-code", "meta", "Hand-picked list of Claude Code commands, agents, hooks, skills", 200, "med"),
    ("davila7/claude-code-templates", "general", "CLI + registry of agents, commands, skills, MCPs and hooks (901 skills, 824 workflows)", 1725, "high"),
    ("qdhenry/Claude-Command-Suite", "commands", "Slash commands, AI agents and skills for dev workflows (12 skills, 304 workflows)", 316, "high"),
    ("0xfurai/claude-code-subagents", "agents", "100+ production-ready domain-specialist development subagents", 100, "high"),
    ("rahulvrane/awesome-claude-agents", "agents", "Community collection of Claude Code subagents", 40, "med"),
    ("vijaythecoder/awesome-claude-agents", "agents", "Orchestrated subagent dev team powered by Claude Code", 24, "med"),
    ("rohitg00/awesome-claude-code-toolkit", "agents", "135 agents, 42 commands, 35 skills, 176+ plugins, hooks, rules", 200, "med"),
    ("aiwonglab/claude_code_agents", "agents", "Production-ready subagents for Claude Code", 50, "med"),
    ("lst97/claude-code-sub-agents", "agents", "33 specialized AI subagents for full-stack development", 33, "high"),
    ("chusri/claude-code-agents", "agents", "75 production-ready domain-specialist subagents", 75, "med"),
    ("dl-ezo/claude-code-sub-agents", "agents", "35 specialized subagents for end-to-end software development", 35, "high"),
    ("iannuttall/claude-agents", "agents", "Custom subagents to copy into a project's .claude/agents/ directory (7 workflows)", 7, "med"),
    ("talknerdytome-labs/claude-agents", "agents", "Production-ready growth marketing subagents for Claude Code", 20, "low"),
    ("hesreallyhim/a-list-of-claude-code-agents", "meta", "Community-submitted index of Claude Code subagents", 10, "med"),
    ("danielrosehill/Claude-Slash-Commands", "commands", "Personal collection of Claude Code slash commands", 30, "med"),
    ("hikarubw/claude-commands", "commands", "6 custom slash commands for daily dev workflows", 6, "high"),
    ("brennercruvinel/CCPlugins", "commands", "23 slash commands for dev workflow, code quality, analysis", 23, "high"),
    ("Comfy-Org/comfy-claude-prompt-library", "commands", "70+ Claude Code commands/prompts for agentic coding", 70, "high"),
    ("langgptai/awesome-claude-prompts", "general", "Curated Claude prompt collection for coding and general use", 50, "med"),
    ("kasperjunge/agent-resources-legacy", "general", "Installable collection of Claude Code skills, commands, subagents", 30, "low"),
    ("ChrisWiles/claude-code-showcase", "general", "Example config with hooks, skills, agents, commands, Actions", 20, "low"),
    ("subinium/awesome-claude-code", "meta", "Curated list of tools, skills, plugins, MCP servers for Claude Code", 80, "med"),
    ("jqueryscript/awesome-claude-code", "meta", "Curated list of tools, integrations, frameworks for Claude Code", 80, "low"),
    # --- 2026-07 batch: AI, architecture, UI, Java, eCommerce, infra ---
    # ai (10 repos, 63 measured items)
    ("anthropics/claude-code", "general", "Claude Code's own repo: commit-push-pr, plus dedupe and triage-issue, which triage its issue tracker through the repo's scripts/gh.sh (3 workflows)", 3, "high"),
    ("anthropics/claude-code-action", "ai", "8 workflows", 8, "high"),
    ("anthropics/claude-agent-sdk-demos", "ai", "Claude Code SDK Demos (5 workflows)", 5, "high"),
    ("anthropics/claude-agent-sdk-python", "ai", "1 skills, 4 workflows", 5, "high"),
    ("comet-ml/opik-claude-code-plugin", "ai", "Log Claude Code sessions to Opik, the open-source LLM observability... (2 skills, 3 workflows)", 5, "high"),
    ("langchain-ai/deepagents", "ai", "The batteries-included agent harness (2 workflows)", 2, "med"),
    ("zenml-io/skills", "ai", "AI coding agent skills for ZenML MLOps workflows - quick wins... (2 workflows)", 2, "med"),
    ("anthropics/claude-agent-sdk-typescript", "ai", "1 workflows", 1, "med"),
    ("anthropics/claude-code-security-review", "ai", "An AI-powered security review GitHub Action using Claude to analyze... (1 workflows)", 1, "med"),
    ("anthropics/cwc-long-running-agents", "ai", "1 workflows", 1, "med"),
    # architecture (2 repos, 21 measured items)
    ("codenamev/ai-software-architect", "architecture", "AI-powered architecture documentation framework with ADRs, reviews... (7 skills, 5 rules, 8 workflows)", 20, "high"),
    ("DavidROliverBA/Daves-Claude-Code-Skills", "architecture", "Reusable Claude Code skills for architecture, diagramming, and... (1 workflows)", 1, "med"),
    # ui (3 repos, 447 measured items)
    ("Community-Access/accessibility-agents", "ui", "Accessibility review agents for Claude Code, GitHub Copilot, and... (111 skills, 268 workflows)", 379, "high"),
    ("pluginagentmarketplace/custom-plugin-nextjs", "ui", "Next.js Development Plugin (18 skills, 24 workflows)", 42, "med"),
    # java (3 repos, 50 measured items)
    ("pluginagentmarketplace/custom-plugin-kotlin", "java", "Kotlin Development Plugin (12 skills, 16 workflows)", 28, "med"),
    ("ducpm2303/claude-java-plugins", "java", "Java developer toolkit for Claude Code - skills, agents, hooks, and... (11 workflows)", 11, "med"),
    ("piomin/claude-ai-spring-boot", "java", "Claude Code template for Spring Boot and other staff (included in the... (5 skills, 6 workflows)", 11, "high"),
    # infra (4 repos, 99 measured items)
    ("cloudflare/agents", "infra", "Build and deploy AI Agents on Cloudflare (2 skills, 40 workflows)", 42, "high"),
    ("eclosion-labs/terraform-cursor-plugin", "infra", "Cursor plugin for terraform (17 skills, 24 workflows)", 41, "med"),
    ("glapsfun/cnative-skills", "infra", "Agentic skills for cloud-native tools (1 skills, 13 workflows)", 14, "low"),
    ("docker/claude-plugins", "infra", "2 workflows", 2, "med"),
    # general (25 repos, 6879 measured items)
    ("davepoon/buildwithclaude", "agents", "A single hub to find Claude Skills, Agents, Commands, Hooks, Plugins... (763 workflows)", 763, "high"),
    ("xu-xiang/everything-claude-code-zh", "general", "everything-claude-code Claude Code agents, skills, hooks, commands... (81 skills, 194 workflows)", 275, "high"),
    ("athola/claude-night-market", "meta", "23 Claude Code plugins: TDD enforcement hooks, git/PR workflows... (15 skills, 194 workflows)", 209, "high"),
    ("zebbern/claude-code-guide", "general", "Claude Code Guide - Setup, Commands, workflows, agents, skills &... (79 skills, 109 workflows)", 188, "high"),
    ("Donchitos/Claude-Code-Game-Studios", "general", "Turn Claude Code into a full game dev studio: studio-role agents and production skills (74 skills, 98 workflows)", 172, "high"),
    ("Galaxy-Dawn/claude-scholar", "general", "Semi-automated research assistant for academic research and software... (45 skills, 71 workflows)", 116, "high"),
    ("secondsky/claude-skills", "backend", "Production-ready skills for Claude Code CLI - Cloudflare, React... (1 skills, 106 workflows)", 107, "high"),
    ("Yeachan-Heo/oh-my-claudecode", "meta", "Teams-first Multi-agent orchestration for Claude Code (41 skills, 49 workflows)", 90, "high"),
    ("giuseppe-trisciuoglio/developer-kit", "general", "Modular plugin marketplace for Claude Code and agentic CLIs, with... (82 workflows)", 82, "high"),
    ("nth5693/gemini-kit", "general", "19 AI Agents + 44 Commands for Gemini CLI - Code 10x faster with auto... (15 skills, 59 workflows)", 74, "high"),
    ("sangrokjung/claude-forge", "general", "Supercharge Claude Code with 11 AI agents, 36 commands & 15 skills... (26 skills, 45 workflows)", 71, "high"),
    ("hoangsonww/Claude-Code-Agent-Monitor", "meta", "A real-time monitoring dashboard for Claude Code, built with SQLite3... (12 skills, 47 workflows)", 59, "high"),
    ("dsifry/metaswarm", "meta", "A self-improving multi-agent orchestration framework for Claude Code... (14 skills, 44 workflows)", 58, "high"),
    ("jezweb/claude-skills", "general", "Skills for Claude Code CLI such as full stack dev Cloudflare, React... (58 workflows)", 58, "high"),
    ("trailofbits/skills", "security", "Trail of Bits Claude Code skills for security research, vulnerability... (98 skills, 41 workflows)", 139, "high"),
    ("syahiidkamil/Software-Engineer-AI-Agent-Atlas", "general", "ATLAS: a senior-engineer layer for Claude Code. Explore with... (20 skills, 21 workflows)", 41, "high"),
    ("alirezarezvani/claude-code-skill-factory", "meta", "Claude Code Skill Factory - A powerful open-source toolkit for... (14 skills, 25 workflows)", 39, "med"),
    ("datopian/portaljs", "data", "AI-native framework for building data portals. Scaffold a full portal... (14 skills, 25 workflows)", 39, "high"),
    ("humanlayer/humanlayer", "meta", "The best way to get AI coding agents to solve hard problems in complex... (33 workflows)", 33, "high"),
    ("darrenhinde/OpenAgentsControl", "meta", "AI agent framework for plan-first development workflows with... (5 skills, 27 workflows)", 32, "high"),
    ("dotnet/skills", "general", "Repository for skills to assist AI coding agents with .NET and C# (5 skills, 26 workflows)", 31, "high"),
    ("centminmod/my-claude-code-setup", "meta", "Shared starter template configuration and CLAUDE.md memory bank system... (7 skills, 1 rules, 20 workflows)", 28, "high"),
    ("hnaymyh123-henry/claude-dev-skill", "meta", "A Claude Code custom skill that turns Claude into a Tech Lead... (24 workflows)", 24, "high"),
    ("anthropics/financial-services", "general", "Financial-services skills and commands: DCF, LBO and merger models, comps, earnings analysis, pitch decks, KYC, fixed income (64 skills, 60 workflows)", 124, "high"),
    ("jeremylongshore/tons-of-skills-marketplace", "general", "471 plugins, 3,069 skills, 347 agents for Claude Code. Open-source... (3482 skills, 771 workflows)", 4253, "med"),
    # meta (6 repos, 350 measured items)
    ("agentlas-ai/Agentlas-OS", "meta", "Agent OS: keep specialist agents in a hub, spin up a temporary... (48 skills, 2 rules, 62 workflows)", 112, "high"),
    ("composio-community/awesome-claude-plugins", "meta", "A curated list of Plugins that let you extend Claude Code with custom... (23 skills, 38 workflows)", 61, "high"),
    ("anthropics/claude-plugins-official", "meta", "Official, Anthropic-managed directory of high quality Claude Code Plugins (40 skills, 68 workflows)", 108, "high"),
    ("glittercowboy/taches-cc-resources", "meta", "A collection of my favorite custom Claude Code resources to make life... (12 skills, 42 workflows)", 54, "high"),
    ("anthropics/claude-cookbooks", "meta", "A collection of notebooks/recipes showcasing some fun and effective... (4 skills, 11 workflows)", 15, "high"),
    # --- end 2026-07 batch ---
    # --- 2026-11 sweep (see the SKILLS section for how it was measured) ---
    ("Imbad0202/academic-research-skills", "general", "Academic research pipeline: deep research, paper writing, peer review, citation checks, systematic-review screening; half its items expect the plugin's own files (5 skills, 21 workflows)", 26, "med"),
    ("microsoft/hve-core", "general", "Microsoft Hypervelocity Engineering for Copilot: PRD, BRD and ADR builders, backlog grooming, code-review, security and accessibility agents, plus language instructions (93 skills, 43 rules, 170 workflows)", 306, "high"),
    ("SuperClaude-Org/SuperClaude_Framework", "commands", "SuperClaude: /sc commands (brainstorm, build, troubleshoot, spec-panel, research) plus persona agents (6 skills, 65 workflows)", 71, "high"),
    ("0xSteph/pentest-ai-agents", "security", "Subagents for authorized penetration testing: recon, exploit chaining, AD and cloud attacks, detection engineering, reports (56 workflows)", 56, "med"),
    ("CloudAI-X/claude-workflow-v2", "general", "Claude Code workflow plugin: plan, review, commit, refactor, test and security-scan commands with role agents (14 skills, 33 workflows)", 47, "med"),
    ("paypal/AI-Toolkit", "backend", "Official PayPal: integration best practices, routing, sandbox and test accounts, error explanations (2 skills, 5 workflows)", 7, "high"),
    ("jaktestowac/awesome-copilot-for-testers", "devops", "Copilot agents, prompts, instructions and skills for test automation: exploratory testing, page objects, API contract tests, quality metrics (52 skills, 8 rules, 90 workflows)", 150, "low"),
    # GET /repos 2026-11-07: not archived, not a fork, pushed that day. Every
    # item is a subagent persona filed under a department dir (engineering
    # 66, specialized 59, marketing 37, game-development 21, gis 13, ...)
    # and named for a role (`software-architect`, `growth-hacker`,
    # `brand-guardian`), so `agents` like VoltAgent's, not one department.
    ("msitarzewski/agency-agents", "agents", "Role-play subagent personas filed by department: engineering, marketing, sales, design, game development, security, GIS and more (284 workflows)", 284, "high"),
    # --- 2026-11-08 sweep (see the SKILLS section for how it was measured) ---
    ("shanraisshan/claude-code-best-practice", "general", "Claude Code best-practice guide's own examples: research, plan and implement (RPI) commands with eight role agents and agent-browser, plus demo weather and time orchestrations and the repo's own docs-drift and presentation agents (9 skills, 34 workflows)", 43, "high"),
    ("FlorianBruniaux/claude-code-ultimate-guide", "general", "Claude Code guide's example skills, commands and agents: plan pipelines, ship and release, CI, git worktrees, handoffs, security audits, agent and skill evals; about 40 of its workflows are guide chapters (96 skills, 154 workflows)", 250, "high"),
    ("CharlesWiltgen/Axiom", "general", "Axiom iOS/xOS development: SwiftUI, concurrency, SwiftData and Core Data, IAP, accessibility, energy and memory audits, Xcode builds and tests, with audit agents and commands for Claude, Codex and Cursor (112 skills, 220 workflows)", 332, "high"),
    ("GRCEngClub/claude-grc-engineering", "security", "GRC engineering: SOC 2, ISO 27001, FedRAMP, NIST, PCI DSS, HIPAA, GDPR and 30+ other framework experts and commands, cloud/SaaS evidence connectors, control mapping, vendor risk, audit diagrams (101 skills, 263 workflows)", 364, "med"),
]

PRIORITY = {"skill": 3, "workflow": 2, "rule": 1}


def rows(pairs, typ):
    for name, category, focus, est, conf in pairs:
        yield {
            "name": name,
            "url": "https://github.com/" + name,
            "type": typ,
            "category": category,
            "focus": focus,
            "est_items": est,
            "confidence": conf,
            "list_only": name in LIST_ONLY,
            "curated": name in CURATED,
            # Only where set: adding a null to every row would rewrite the
            # whole generated file to say nothing about 460 registries.
            **({"self_installing": SELF_INSTALLING[name]}
               if name in SELF_INSTALLING else {}),
            **({"formerly": list(FORMERLY[name])} if name in FORMERLY else {}),
            **({"archived": True} if name in ARCHIVED else {}),
        }


def build_payload() -> dict:
    """Assemble the registries payload from the SKILLS/RULES/WORKFLOWS tuples.

    Pure function of the source tuples — no I/O — so both the writer and the
    ``--check`` verifier render byte-for-byte identical output.
    """
    by_name: dict = {}
    for entry in list(rows(SKILLS, "skill")) + list(rows(RULES, "rule")) + \
            list(rows(WORKFLOWS, "workflow")):
        prev = by_name.get(entry["name"])
        if prev is None:
            by_name[entry["name"]] = entry
            continue
        # keep the more authoritative type; merge the other into also_types
        keep, drop = (prev, entry) if PRIORITY[prev["type"]] >= PRIORITY[entry["type"]] \
            else (entry, prev)
        also = set(keep.get("also_types", [])) | {drop["type"]}
        keep["also_types"] = sorted(also)
        keep["est_items"] = max(keep["est_items"], drop["est_items"])
        by_name[keep["name"]] = keep

    entries = sorted(by_name.values(), key=lambda e: (e["type"], e["name"].lower()))
    scannable = [e for e in entries if not e["list_only"]]
    return {
        "generated_note": "Curated skill/rule/workflow registries for boost. "
                          "est_items are research estimates; verify by tapping. "
                          "list_only repos are index/awesome lists that link out.",
        "count": len(entries),
        "est_items_total": sum(e["est_items"] for e in entries),
        "est_items_scannable": sum(e["est_items"] for e in scannable),
        "registries": entries,
    }


def render(payload: dict) -> str:
    """Serialize a payload to the exact on-disk representation."""
    return json.dumps(payload, indent=2) + "\n"


def _summary(payload: dict) -> None:
    entries = payload["registries"]
    scannable = [e for e in entries if not e["list_only"]]
    print("registries: %d  (scannable %d, list-only %d)"
          % (len(entries), len(scannable), len(entries) - len(scannable)))
    print("est items total: %d   scannable: %d"
          % (payload["est_items_total"], payload["est_items_scannable"]))
    by_type: dict = {}
    for e in entries:
        by_type.setdefault(e["type"], [0, 0])
        by_type[e["type"]][0] += 1
        by_type[e["type"]][1] += e["est_items"]
    for typ, (n, est) in sorted(by_type.items()):
        print("  %-9s %3d repos  ~%d items" % (typ, n, est))


def _fetch_repo(name: str, token: str | None) -> dict:
    """GET /repos/<name>. urllib follows GitHub's 301 for a renamed repo."""
    import urllib.request

    req = urllib.request.Request(  # noqa: S310  the https prefix is a literal
        "https://api.github.com/repos/%s" % name,
        headers={"Accept": "application/vnd.github+json",
                 "User-Agent": "boost-registry-audit"})
    if token:
        req.add_header("Authorization", "token %s" % token)
    with urllib.request.urlopen(req, timeout=30) as fh:  # noqa: S310  same
        data = json.loads(fh.read().decode("utf-8"))
    return data if isinstance(data, dict) else {}


def _report_renamed(renamed: list[tuple[str, str]], names: list[str]) -> None:
    listed = {n.lower() for n in names}
    for old, new in renamed:
        # A rename onto a name that already has a row is a duplicate to drop,
        # not a row to move.
        print("renamed   %s -> %s%s" % (
            old, new, "  (already listed)" if new.lower() in listed else ""))


def verify_live(names: list[str], token: str | None = None) -> int:
    """Report which of ``names`` no longer resolve on GitHub, or moved.

    Deliberately NOT part of `--check` or any required gate. The lesson
    `tests/eval/taps.txt` already records — pin third-party repos, never let
    someone else's push decide whether our build is green — applies here twice
    over: a required check that queries 470 repos would go red the day any one
    of them is deleted, which is a fact about GitHub rather than about this
    commit. Run it when curating, and record what it finds in RETIRED.

    A renamed repo answers 301, and urlopen follows it to the new name without
    a word, so a sweep that only read ``archived`` passed five stale rows as
    healthy. The body's ``full_name`` is the name the repo has now; when it is
    not the row's (case aside — GitHub resolves either case), the row is
    reported as renamed so it can be moved before a later sweep mistakes the
    new name for a new candidate.

    Returns the number of repos that could not be resolved.
    """
    import http.client
    import urllib.error

    missing, archived, renamed = [], [], []
    for i, name in enumerate(names, 1):
        try:
            data = _fetch_repo(name, token)
            if data.get("archived"):
                archived.append(name)
            full = str(data.get("full_name") or name)
            if full.lower() != name.lower():
                renamed.append((name, full))
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 451):
                missing.append(name)
            else:                       # rate limit, transient 5xx — not a verdict
                print("  ? %-50s HTTP %s" % (name, exc.code), file=sys.stderr)
        except (OSError, http.client.HTTPException,
                json.JSONDecodeError) as exc:
            # A truncated response is a fact about the network, not about the
            # repo — 470 sequential requests will hit one, and a sweep that
            # aborts on it reports "clean" for everything it never reached.
            print("  ? %-50s %s" % (name, exc), file=sys.stderr)
        if i % 50 == 0:
            print("  ...%d/%d" % (i, len(names)), file=sys.stderr)

    for name in archived:
        print("archived  %s" % name)
    _report_renamed(renamed, names)
    for name in missing:
        print("MISSING   %s" % name)
    print("%d checked: %d missing, %d archived, %d renamed"
          % (len(names), len(missing), len(archived), len(renamed)),
          file=sys.stderr)
    return len(missing)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true",
        help="verify the committed JSON matches a fresh build; exit 1 on drift "
             "(does not write). Used in CI to catch un-regenerated edits.",
    )
    parser.add_argument(
        "--verify-live", action="store_true",
        help="ask GitHub about every shipped registry and print the ones that "
             "are missing, archived or renamed (exit 1 only for missing). "
             "Needs network; never part of a gate. Set "
             "GITHUB_TOKEN to lift the 60/hour anonymous rate limit.",
    )
    args = parser.parse_args(argv)

    payload = build_payload()
    fresh = render(payload)

    if args.verify_live:
        import os
        names = [e["name"] for e in payload["registries"]]
        return 1 if verify_live(names, os.environ.get("GITHUB_TOKEN")) else 0

    if args.check:
        current = DEST.read_text(encoding="utf-8") if DEST.exists() else ""
        if current != fresh:
            print(
                "ERROR: %s is out of date — regenerate it with\n"
                "    python3 scripts/build_registries.py\n"
                "and commit the result (see CONTRIBUTING.md)." % DEST,
                file=sys.stderr,
            )
            return 1
        print("%s is up to date." % DEST)
        return 0

    DEST.parent.mkdir(parents=True, exist_ok=True)
    DEST.write_text(fresh, encoding="utf-8")
    print("wrote %s" % DEST)
    _summary(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
