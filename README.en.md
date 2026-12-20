# AutoResearch

[简体中文](README.md) · **English**　|　[Download the latest release](https://github.com/Sik35943/AutoResearch/releases/latest)

AutoResearch is a local workspace for running parallel research agents. Give the Director a question and criteria for success. It proposes several lines of inquiry, and each branch can split again as evidence comes in. Follow the derivations, experiments and reviews, or pause and resume from a checkpoint.

## A research tree in motion

**How does amplitude affect a pendulum’s period?** On the left, one branch starts from conservation of energy and works down to the first amplitude correction. On the right, another branch tests different release angles. A branch can go deeper while its siblings are still running.

[![Pendulum research tree with seven branches across three levels and three tasks running concurrently](docs/images/tree-en.png)](docs/images/tree-en.png)

*Actual workbench running the scheduler with simulated model responses. The interface is in Chinese, with English research tasks in this example. Click to enlarge.*

## Architecture

```mermaid
flowchart TD
    Q["Question and success criteria"] --> D["Director"]
    L["Literature researcher"] -->|Sourced leads| D
    D --> A["Branch A"]
    D --> B["Branch B"]
    A --> A1["Explore A.1"]
    A --> A2["Explore A.2"]
    A1 & A2 & B --> R["Save reports, scripts and figures"]
    R --> O["Separate organizer"]
    O -->|Candidate claim| V["Sandbox replay"]
    V -->|Pass| C["Independent critic"]
    C -->|Pass| K["L2 verified assets"]
    C -->|Inconclusive or refuted| F["L1 conjectures or L-Neg counterexamples"]
    V -->|Fail| F
    K --> S["Shared blackboard"]
    F --> S
    S -->|Periodic review| D
    classDef core fill:#5146cc,stroke:#4338ca,color:#ffffff
    classDef verified fill:#e0f6ed,stroke:#159877,color:#135846
    class D,S core
    class K verified
```

- **Research first, structure later.** Each branch has its own workspace and session. Codex CLI and Antigravity CLI can use native tools and subagents within their configured permissions. AutoResearch saves the report before a separate call extracts scheduling decisions. If extraction fails, the original report is available for retry.
- **Branches share evidence.** A blocked branch can post an open question and wait. When a verified result matches, the scheduler wakes the requester and can start a synthesis branch with multiple parents. The literature researcher follows up on gaps and counterexamples.
- **Claims face two checks.** A sandbox reruns the verification script. A critic in a fresh context then challenges assumptions and looks for counterexamples. L2 records passage through both checks. Human review remains essential to assess the scope and strength of the evidence.
- **Projects travel with their checkpoints.** Each `.arproj` keeps its own branches, blackboard, reports, activity history and checkpoints. A graceful pause or subscription reserve threshold stops new work and lets current calls finish. Resume keeps the same pinned models.

## Get started

Download the installer for Windows x64, Apple Silicon macOS or Linux x86-64 from [GitHub Releases](https://github.com/Sik35943/AutoResearch/releases/latest). Open Settings (系统设置) and connect a signed-in CLI or configure a model API.

Select New Topic (新建课题), describe your question or draft it with the prompt assistant, confirm the model and success criteria, then start research (开始研究).

Project files stay on your machine. Selected model providers may receive the question and relevant excerpts, so check that you can share those materials.

[Detailed guide in Chinese](docs/guide.zh-CN.md) · [Release history](https://github.com/Sik35943/AutoResearch/releases)
