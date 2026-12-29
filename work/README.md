# V1.3 源码（与 Release 对应）

本目录为 2026-12-13 发布的 [V1.3](https://github.com/Gao2007/zzz-auction-automation/releases/tag/V1.3) 对应的本地维护源码。既有发布附件、旧源码压缩包和 Release 标签均保留。

## 版本校验

- V1.3.exe：`fb95be2be3b1ae1e1a086bb37cdc42bc9ad7f4254bb8efd1b050dd5c456ea545`
- V1.3.7z：`e85200373a4896f8a5b9bfeef2926a3460cb2d77c8b359091f4b714b23c489e7`
- default.txt：`4ea9ec10dc7db415d6c38bf7a585bf35862fc8eda651e9455a148289aae2aa8c`

三项 SHA-256 均与 GitHub Release 公布的摘要一致。用 Python 3.12 编译维护源码，并与此 EXE 内的 PyInstaller 归档代码对象比较，九个嵌入业务模块、入口模块、内置图鉴和估值数据全部匹配。源码 SHA-256 见 [SHA256SUMS.txt](SHA256SUMS.txt)。

## 构建范围和依赖

- `auction_*.py` 为维护的业务逻辑源码；`advisor_version.txt` 为版本号。
- `catalog_seed.json` 与 `original_items.json` 为此版本已经嵌入公开 EXE 的数据；前者含 227 条估值校准记录。
- `build_valuation_advisor.py` 为原构建脚本，依赖 `repack_cuda.py`、Windows、Python 3.12 以及 7-Zip（完整压缩包）。
- 构建脚本还依赖原始基底 `../outputs/ZZZAuctionAdvisor_CUDA/ZZZAuctionAdvisor_MidOnly_CUDA.exe`（SHA-256：`fa80683354f8ec35ca57671a0714bc4fe8bfae903ec76f21f680e4e882a5087c`）及配套 `_internal` 运行库。该基底本身是已编译程序，不是可编辑的 Python 源码；本次不重新分发基底程序。此目录不是从零完整构建原始程序的独立源码。
- 本次完成发布版的静态一致性核验，未执行发布程序或重新发布构建产物。

`check_*.py` 是本地辅助检查脚本。未上传额外历史运行记录、截图、缓存、私有路径脚本或第三方运行库。请参阅主仓库 [使用声明](../DISCLAIMER.md) 与原 Release。
