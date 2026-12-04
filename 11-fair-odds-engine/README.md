# 足球公平赔率定价与回测系统（Football Fair-Odds Pricing & Backtest Engine）

一套复刻职业精算机构（Pinnacle）初盘定价逻辑的四层足球公平赔率精算与防穿越回测系统。

## 架构铁律：「100% 纯本地确定性量化底座 + 轻量可插拔外挂情报层」

1. **Layer 1：数据接入与防穿越存储层（`src/data/`）**
   - 自动拉取并本地缓存 `football-data.co.uk` 五大联赛（英超 `E0`、西甲 `SP1`、德甲 `D1`、意甲 `I1`、法甲 `F1`）多赛季历史比分、射门/射正统计及 Pinnacle / Bet365 初终盘赔率；
   - 支持外部 `Understat / FBref` `NPxG` 扩展接口与纯本地射门质量 `Shot-Quality NPxG` 降噪器；
   - SQLite 仓储强制执行 **2.2 小时完场隔离窗口（`get_finished_before`）**，从根源杜绝未来函数。
2. **Layer 2：统计学定价底座（`src/models/dixon_coles.py`）**
   - 基于 `scipy.optimize.minimize(L-BFGS-B)` 与**手推精确解析梯度**实现 Time-Decayed Dixon-Coles 极大似然拟合；
   - 支持时间衰减率 $\xi$ 自动交叉验证寻优，以及 `0.7 * NPxG + 0.3 * Actual_Goals` 混合拟似然目标。
3. **Layer 3：上下文特征与机器学习残差校准层（`src/models/elo.py`, `features.py`, `ml_calibrator.py`）**
   - 动态主客场 ClubElo + 近 5/15 场 `NPxG` 统治力 + 终结运气回归特征（`Actual GD - NPxG Diff`）；
   - 以 $\ln P_{\text{DC}}$ 为 `LightGBM` 基准偏置（`init_score`），内置防过拟合特征回滚门禁与 `Dirichlet / Isotonic` 校准对比，并精确映射回 $10 \times 10$ 比分矩阵。
4. **Layer 4：全盘口衍生定价与实战看板（`src/pricing/`, `src/engine_service.py`, `app.py`）**
   - 从 $10 \times 10$ 比分矩阵精确推导 **1X2、任意亚盘（含 `±0.25 / ±0.75` 四分之一拆单赢半/输半与整数走水盘）、任意大小球、Top-5 波胆** 的无水公平赔率；
   - 内置 **Shin's Method（辛氏法）** 与 **Power Method（幂次法）** 赔率去水、五态对数效用 `0.25x` 分数凯利及初终盘跨档暴变监控；
   - `src/intel/llm_parser.py` 提供严格解耦的可选轻量情报解析器（无 API Key 时自动运行纯本地正则规则引擎）。

## 快速使用指南

```powershell
cd d:\Pycharm_study\football\fair_odds_engine

# 1. 运行全量单元测试（Phase 1 ~ Phase 4 全覆盖）
& "D:\anaconda\python.exe" -m pytest -v

# 2. 复现三个阶段的 Walk-Forward 回测报告与图表
& "D:\anaconda\python.exe" scripts\run_phase1.py
& "D:\anaconda\python.exe" scripts\run_phase2.py
& "D:\anaconda\python.exe" scripts\run_phase3.py

# 3. 启动本地交互式 Streamlit 看盘工作台（或直接双击 start_dashboard.bat）
& "D:\anaconda\python.exe" -m streamlit run app.py
```
