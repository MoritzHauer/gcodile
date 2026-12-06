# Architecture

How gcodile is built, what it must keep true, and why. arc42-lite: a few short sections, Mermaid diagrams and
decision records (ADRs), kept next to the code they describe.

| File | arc42 | Content |
|---|---|---|
| [01-introduction-and-goals.md](01-introduction-and-goals.md) | 1, 10 | Purpose, stakeholders, quality goals as scenarios with a measure |
| [02-constraints.md](02-constraints.md) | 2 | Technical, organisational and convention constraints |
| [03-context.md](03-context.md) | 3 | Who and what gcodile talks to, and the process boundaries |
| [04-solution-strategy.md](04-solution-strategy.md) | 4, 8 | The approach per quality goal, and the cross-cutting concepts |
| [05-building-blocks.md](05-building-blocks.md) | 5 | Modules by layer and the layer rules |
| [contracts.md](contracts.md) | 5 | The external contracts: job.json, the handshake, pair.json, `gcodile settings`, the G-code dialect, profiles, project.json, job.py, `.inx`; what is versioned |
| [06-runtime.md](06-runtime.md) | 6 | Key scenarios as sequence diagrams, with measured times |
| [07-deployment.md](07-deployment.md) | 7 | The packaging matrix: wheel, platforms, native wheels, Inkscape extension |
| [hard-to-change.md](hard-to-change.md) | - | What is expensive to change, and what is easy to extend |
| [11-risks-and-debt.md](11-risks-and-debt.md) | 11 | Risks (`R…`) and debt (`D…`) with ids and a next step each |
| [12-glossary.md](12-glossary.md) | 12 | Domain and technical terms |
| [adr/](adr/README.md) | 9 | Decision records |

Folded or omitted:
- Section 8 (cross-cutting concepts) is part of [04-solution-strategy.md](04-solution-strategy.md).
- Section 10 (quality requirements) is the quality goal table in [01-introduction-and-goals.md](01-introduction-and-goals.md);
  the measured budgets that check some of them are in [bench/](../../bench/README.md).
- There is no section 9 file: the decisions are the ADRs.

The goal (one reusable core, thin host adapters, a staged path to Rust) is in [target/](target/README.md), apart from these current-state sections.

## Rules for these docs

- Describe what `main` does today and cite the file. Work that is planned or in flight appears only as a risk or
  debt item with its id in [11-risks-and-debt.md](11-risks-and-debt.md), never as done.
- Diagrams are Mermaid blocks, one level of abstraction each.
- Quality goals are scenarios with a measure, not adjectives.
- A change that touches an entry in [hard-to-change.md](hard-to-change.md), a layer rule, a process boundary or
  a native dependency needs an ADR ([adr/README.md](adr/README.md) says when). The ADR lands in the same PR as
  the sections, diagrams and rules it changes.
- Measured numbers name the command that measured them and the commit they were measured on.
