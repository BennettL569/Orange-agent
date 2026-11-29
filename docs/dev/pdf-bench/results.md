Generated 2026-11-29T03:44:22Z on Apple M4 (16.0 GB, macOS-27.2.1-arm64-arm-64bit).

| Parser | Tier | Text F1 | Recall | Prose recall | Precision | Reading order | Math ≥80 | Math score | Control ≥80 | Control score | Table cells | Table rows | Boilerplate % | Garbage % |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| orange | 0 | 97.5 | 99.1 | 99.7 | 95.9 | 94.6 | 96.8 | 96.40 | 0.0 | 37.14 | 99.1 | 97.2 | 0.12 | 0.05 |
| pdfminer | 0 | 97.8 | 99.0 | 99.7 | 96.5 | 92.4 | 79.3 | 88.64 | 0.0 | 36.98 | 96.9 | 3.2 | 0.12 | 2.70 |
| pypdf | 0 | 97.5 | 99.2 | 99.8 | 95.8 | 94.6 | 96.3 | 96.26 | 0.0 | 37.13 | 99.0 | 94.4 | 0.21 | 0.27 |
| pypdfium2 | 0 | 97.6 | 99.0 | 99.8 | 96.3 | 94.6 | 93.7 | 93.28 | 0.0 | 36.83 | 98.5 | 88.9 | 0.19 | 0.22 |
| docling | 1 | 97.7 | 97.1 | 99.4 | 98.3 | 94.4 | 0.1 | 46.18 | 0.0 | 34.39 | 99.1 | 94.8 | 0.05 | 0.00 |
| docling-formula | 1 | 98.6 | 99.3 | 99.4 | 98.0 | 94.3 | 100.0 | 99.70 | – | – | – | – | 0.00 | 0.00 |
| mineru-basic | 1 | 98.9 | 99.4 | 99.7 | 98.4 | 94.9 | 100.0 | 99.44 | 0.0 | 36.89 | 96.9 | 83.9 | 0.05 | 0.03 |
| mineru-standard | 1 | 98.9 | 99.3 | 99.6 | 98.4 | 94.9 | 100.0 | 99.44 | 0.0 | 36.90 | 96.3 | 86.6 | 0.05 | 0.02 |

| Parser | Version | Docs OK | s/page | Start-up s | Peak RSS MB | Install MB | Models MB | No-network sandbox | License |
|---|---|---|---|---|---|---|---|---|---|
| orange | 0.1.0 | 10/10 | 0.023 | 0.06 | 205 | – | – | yes | Apache-2.0 |
| pdfminer | 20260107 | 10/10 | 0.046 | 0.02 | 89 | 20.57 | – | yes | MIT |
| pypdf | 7.1.1 | 10/10 | 0.022 | 0.02 | 183 | 1.74 | – | yes | BSD-3-Clause |
| pypdfium2 | 5.15.2 | 10/10 | 0.002 | 0.02 | 111 | 7.85 | – | yes | Apache-2.0 OR BSD-3-Clause (PDFium: BSD-3-Clause; bundled third-party code permissive) |
| docling | 2.151.1 | 10/10 | 0.328 | 3.09 | 4258 | 1098.68 | 1279 | yes | MIT |
| docling-formula | 2.151.1 | 1/1 (9 not run) | 75.280 | 6.07 | 3608 | 1098.68 | 1279 | yes | MIT |
| mineru-basic | 4.2.3 | 10/10 | 1.609 | 4.64 | 6465 | 1211.85 | 2037 | yes | MinerU Open Source License (Apache-2.0 + extra terms: commercial licence above 100 M MAU or USD 20 M monthly revenue, attribution for online services) |
| mineru-standard | 4.2.3 | 10/10 | 3.694 | 6.27 | 6293 | 1211.85 | 2037 | yes | MinerU Open Source License (Apache-2.0 + extra terms) |

Text F1 per paper (%):

| Paper | Group | Pages | orange | pdfminer | pypdf | pypdfium2 | docling | docling-formula | mineru-basic | mineru-standard |
|---|---|---|---|---|---|---|---|---|---|---|
| 1312.6114v11 | cs-ai | 14 | 98.5 | 98.4 | 98.5 | 98.1 | 96.8 | 98.6 | 99.1 | 99.1 |
| 1512.03385v1 | cs-ai | 12 | 98.3 | 98.3 | 98.5 | 98.5 | 99.3 | – | 99.6 | 99.6 |
| 1706.03762v7 | cs-ai | 15 | 96.9 | 98.7 | 97.0 | 97.1 | 98.8 | – | 99.4 | 99.4 |
| 1707.09571v2 | eng | 22 | 96.9 | 96.2 | 96.9 | 96.6 | 97.1 | – | 98.0 | 98.1 |
| 1710.10324v3 | eng | 15 | 97.7 | 97.9 | 97.7 | 98.2 | 98.3 | – | 99.2 | 99.2 |
| 1908.10407v2 | eng | 51 | 96.9 | 98.0 | 96.0 | 96.2 | 96.3 | – | 98.9 | 98.9 |
| 2003.02751v2 | eng | 24 | 98.8 | 98.8 | 98.9 | 98.8 | 98.2 | – | 99.5 | 99.5 |
| 2006.11239v2 | cs-ai | 25 | 96.6 | 96.5 | 96.6 | 98.3 | 96.5 | – | 98.8 | 98.6 |
| 2102.01010v1 | eng | 13 | 97.4 | 97.7 | 97.5 | 97.4 | 99.2 | – | 99.2 | 99.3 |
| 2106.09685v2 | cs-ai | 26 | 96.9 | 97.1 | 97.0 | 96.9 | 96.3 | – | 97.0 | 96.9 |
