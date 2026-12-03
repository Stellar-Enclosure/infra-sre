# 历史记录总索引

本目录仅存历史 Markdown/JSON/TSV/TXT 证据及阶段计划，不含生产运行脚本。原始 JSON/TSV/TXT 内容保持不变；Markdown 仅修复失效链接和引用。记录中的旧命令、容量和路径属于当时事实，不构成当前执行授权。

| 原阶段 | 归档 | 原文件数 |
| --- | --- | ---: |
| 01-pve-host | [01-pve-host/](01-pve-host/) | 1 |
| 03-rocky-template | [03-rocky-template/](03-rocky-template/) | 1 |
| 04-admin-bootstrap | [04-admin-bootstrap/](04-admin-bootstrap/) | 1 |
| 05-vm-provisioning | [05-vm-provisioning/](05-vm-provisioning/) | 10 |
| 06-foundation-services | [06-foundation-services/](06-foundation-services/) | 2 |
| 07-node-baseline | [07-node-baseline/](07-node-baseline/) | 7 |
| 08-kubernetes | [08-kubernetes/](08-kubernetes/) | 1 |
| 09-network-and-gateway | [09-network-and-gateway/](09-network-and-gateway/) | 2 |
| 10-storage-and-data | [10-storage-and-data/](10-storage-and-data/) | 2 |
| 11-delivery-platform | [11-delivery-platform/](11-delivery-platform/) | 2 |
| 12-observability | [12-observability/](12-observability/) | 4 |
| 13-security-and-recovery | [13-security-and-recovery/](13-security-and-recovery/) | 11 |

Stage 02 初始目录未发现独立 records。audit/before 与 audit/after 收入 Stage 13 的 audit 子目录；audit/collect.py 等运行代码留在 modules/security-dr/audit。原 Stage 11/12/13 的 PLAN.md 归档到相应阶段，现态说明保留在模块中。

冷启动依赖见 [bootstrap](../bootstrap/README.md)，日常手册见 [RUNBOOK](../RUNBOOK.md)，完整守恒映射见 [step3-file-map.json](../docs/step3-file-map.json)。
