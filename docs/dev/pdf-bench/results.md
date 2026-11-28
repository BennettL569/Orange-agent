Generated 2026-11-28T20:54:33Z on Apple M4 (16.0 GB, macOS-27.2.1-arm64-arm-64bit).

| Parser | Tier | Text F1 | Recall | Precision | Reading order | Math ≥80 | Math score | Math control | Table cells | Table rows | Boilerplate % | Garbage % |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| orange | 0 | 94.9 | 96.7 | 93.3 | 94.5 | 96.4 | 95.95 | 0.0 | 99.1 | 97.1 | 0.12 | 0.05 |
| pdfminer | 0 | 95.3 | 96.7 | 94.0 | 92.3 | 78.8 | 88.19 | 0.0 | 96.9 | 3.2 | 0.12 | 2.70 |
| pypdf | 0 | 94.9 | 96.7 | 93.2 | 94.5 | 95.9 | 95.80 | 0.0 | 98.9 | 94.3 | 0.21 | 0.27 |
| pypdfium2 | 0 | 95.2 | 96.8 | 93.9 | 94.5 | 93.2 | 92.83 | 0.0 | 98.5 | 88.8 | 0.19 | 0.22 |
| docling | 1 | 96.2 | 95.8 | 96.7 | 94.3 | 0.1 | 46.08 | 0.0 | 99.1 | 94.7 | 0.05 | 0.00 |
| docling-formula | 1 | 97.2 | 99.2 | 95.2 | 94.2 | 100.0 | 99.11 | – | – | – | 0.00 | 0.00 |
| mineru-basic | 1 | 97.2 | 96.1 | 98.5 | 94.7 | 100.0 | 99.23 | 0.0 | 96.9 | 83.7 | 0.08 | 0.08 |
| mineru-standard | 1 | 97.7 | 97.0 | 98.5 | 94.6 | 99.7 | 99.23 | 0.0 | 96.3 | 86.6 | 0.08 | 0.02 |

| Parser | Version | Docs OK | s/page | Start-up s | Peak RSS MB | Install MB | Models MB | No-network sandbox | License |
|---|---|---|---|---|---|---|---|---|---|
| orange | 0.1.0 | 10/10 | 0.023 | 0.09 | 204 | – | – | yes | Apache-2.0 |
| pdfminer | 20260107 | 10/10 | 0.046 | 0.03 | 88 | 9.23 | – | yes | MIT |
| pypdf | 7.1.1 | 10/10 | 0.022 | 0.06 | 182 | 1.74 | – | yes | BSD-3-Clause |
| pypdfium2 | 5.15.2 | 10/10 | 0.002 | 0.17 | 110 | 7.85 | – | yes | Apache-2.0 OR BSD-3-Clause (PDFium: BSD-3-Clause; bundled third-party code permissive) |
| docling | 2.151.1 | 10/10 | 0.318 | 5.39 | 4436 | 1098.10 | 1279 | yes | MIT |
| docling-formula | 2.151.1 | 1/1 (9 not run) | 84.323 | 5.02 | 3629 | 1098.68 | 1279 | yes | MIT |
| mineru-basic | 4.2.3 | 10/10 | 1.953 | 4.71 | 5582 | 1210.83 | 2037 | yes | MinerU Open Source License (Apache-2.0 + extra terms: commercial licence above 100 M MAU or USD 20 M monthly revenue, attribution for online services) |
| mineru-standard | 4.2.3 | 10/10 | 4.694 | 5.15 | 5981 | 1211.85 | 2037 | yes | MinerU Open Source License (Apache-2.0 + extra terms) |

Text F1 per paper (%):

| Paper | Group | Pages | orange | pdfminer | pypdf | pypdfium2 | docling | docling-formula | mineru-basic | mineru-standard |
|---|---|---|---|---|---|---|---|---|---|---|
| 1312.6114v11 | cs-ai | 14 | 95.9 | 96.0 | 96.0 | 95.9 | 96.7 | 97.2 | 97.8 | 99.0 |
| 1512.03385v1 | cs-ai | 12 | 98.2 | 98.2 | 98.4 | 98.4 | 99.3 | – | 99.5 | 99.5 |
| 1706.03762v7 | cs-ai | 15 | 96.5 | 98.3 | 96.6 | 96.7 | 98.1 | – | 99.0 | 99.4 |
| 1707.09571v2 | eng | 22 | 92.0 | 91.7 | 92.0 | 92.1 | 92.9 | – | 94.5 | 94.9 |
| 1710.10324v3 | eng | 15 | 93.7 | 93.9 | 93.7 | 94.0 | 95.0 | – | 95.4 | 95.6 |
| 1908.10407v2 | eng | 51 | 94.4 | 95.5 | 93.6 | 94.4 | 96.4 | – | 97.9 | 98.5 |
| 2003.02751v2 | eng | 24 | 96.1 | 96.1 | 96.2 | 96.5 | 97.0 | – | 98.0 | 98.8 |
| 2006.11239v2 | cs-ai | 25 | 93.9 | 94.0 | 93.9 | 95.9 | 96.5 | – | 98.4 | 98.6 |
| 2102.01010v1 | eng | 13 | 93.4 | 93.7 | 93.5 | 93.4 | 95.1 | – | 95.2 | 95.4 |
| 2106.09685v2 | cs-ai | 26 | 94.9 | 95.2 | 95.1 | 95.1 | 95.5 | – | 96.8 | 97.2 |
