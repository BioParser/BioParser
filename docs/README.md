# BioParser documentation

Start with the [root README](../README.md) to get the stack running. These guides cover the rest.

## Running and using BioParser

| Document | Contents |
|----------|----------|
| [docker-compose.md](docker-compose.md) | Services, configuration, secrets, hot reload, HTTPS |
| [api.md](api.md) | HTTP API reference for clients |
| [logs-quick-guide.md](logs-quick-guide.md) | Reading and searching logs in Grafana |
| [../manifests/README.md](../manifests/README.md) | OKD and Kubernetes deployment |

## How it works

| Document | Contents |
|----------|----------|
| [architecture.md](architecture.md) | Components, job lifecycle, artifacts and storage |
| [parser.md](parser.md) | The MinerU parser backend and its image |
| [parser-artifact.md](parser-artifact.md) | The JSON a parser writes: blocks, tables and positions |
| [extractor.md](extractor.md) | The extraction pipeline, model use and settings |
| [extraction-artifact.md](extraction-artifact.md) | The JSON an extractor writes, with evidence |
| [ets-adapter.md](ets-adapter.md) | How extracted observations become ETS rows |
| [annotation.md](annotation.md) | The 20 ETS columns and the labelling rules |
| [Model fine-tuning](https://github.com/BioParser/fine-tuning) | Companion repository for training datasets, fine-tuning, and F1 evaluation |

## Contributing

| Document | Contents |
|----------|----------|
| [../CONTRIBUTING.md](../CONTRIBUTING.md) | Branching, reviews, definition of done, local setup, checks |
| [releasing.md](releasing.md) | Semantic versioning, Conventional Commits PR titles, and publishing releases |
| [../scripts/README.md](../scripts/README.md) | Host helper scripts |

## Later work

| Document | Contents |
|----------|----------|
| [further-development.md](further-development.md) | Open gaps and later work after the current handover |
