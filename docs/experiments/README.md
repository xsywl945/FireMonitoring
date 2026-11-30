# 实验

这些脚本只做计算和画图。输入文件不存在就退出，不会补一组数冒充结果。仓库里能直接跑完的，是合成数据或固定假响应；图和 JSON 里会写明。

中文用本机的 Droid Sans Fallback，拉丁字母和数字用 DejaVu Sans。没有 Droid Sans Fallback 时改用仓库里的文泉驿微米黑，告警 PDF 也是这套字。

受控小火要先得到保卫处批准，现场备好灭火器，并有人监护。脚本不会替你做这些。

## 定位误差

### 无火标靶：从原始画面生成轮次 CSV

1. 在同一次共享板标定中保存每台相机的标定 JSON。可在本机用管理员会话读取 `GET /api/v1/cameras`，按相机的数据库 `id` 分开保存各记录的 `calibration` 对象，不把账号、令牌、设备地址或整份配置存入数据包。同一数据包的各标定文件必须来自**同一次**标定；换板位置或移动相机后，用新 `setup_id` 和新数据包。
2. 独立量出标靶在板坐标系中的 XYZ（米）。标靶保持静止，逐台确认屏幕画面是相应的 A–D 实况且已更新，用管理员接口 `GET /api/v1/cameras/{id}/frame` 保存原始 PNG。记录保存时间及新鲜度确认，时间使用带时区的 ISO 格式。该接口给的是缓存中的最新帧，HTTP 成功不证明确实更新；不要把记录时间写成曝光时间。不要用缩放截图、给图片加旋转或按求解结果修正标注。用原图像素识别同一个点，不可见标 `null`，没有原图的相机不填该 `marks` 项；两种情况都保留原计划的相机组。
3. 复制 [数据包结构示例](../../experiments/examples/surveyed_targets.json)，替换示例坐标和文件名。路径相对于 JSON 所在目录；`landmark_sigma_px` 用系统标定配置，`mark_sigma_px` 是人工标注的像素标准差假设，开跑前固定并留档。对同一次观测可以预先指定二路与四路方案，不按看到结果后最好的机位挑组。手工标记和测量真值分开记录；真值只进入 CSV，不进入求解器。

```bash
python -m experiments.surveyed_targets --bundle field/survey.json --out field/attempts.csv
python -m experiments.localization_error --attempts field/attempts.csv --out field/report
```

用项目装好的 Python 环境运行。工具复用正式几何求解器，不调用 YOLO、LLM 或任何硬件模块。缺少足够观测时保留失败轮次；尺寸不符或读图有问题的相机不参与，排除原因输出到终端（建议将标准错误也留存）。CSV 已存在时不覆盖。它不替代 live detector 试验，也不把离线处理时间计入实时告警延迟。保留原图、标定、测量记录和命令输出于本机。

### 汇总轮次

现场验收用一轮一行的原始记录表，包括未告警、不可定位或超时的轮次。[格式示例 CSV](../../experiments/examples/localization_attempts.csv) 是虚构示例，复制表头后填实际数据，不把示例当实测。

```bash
python -m experiments.localization_error --attempts 轮次.csv --out measurements/localization
```

- `trial_id` 每轮唯一；`setup_id` 是标定布局的版本，重标后换 ID；`condition` 区分例如无遮挡、遮挡、等待开关；`point_id` 是同一布局内的测量靶点。建议预先录入计划轮次，结束时逐行核对，不删失败行。
- `method` 为 `surveyed_geometry`（人工标记独立测量目标，只测几何）、`live_detector`（实况检测）、`recorded_detector`（有真值的回放检测）。按布局、方法、条件和**启用相机数**比较；不要把总计用作不同方法之间的结论。
- 以分号分隔 2–4 台已启用机位、实际有目标观测的机位、最终支持有效坐标的机位；无观测或无有效坐标时相应列可为空。真值总是填写同一标定坐标系下的 XYZ，单位米。只有 `ESTIMATED` 填三项估计坐标和至少 2 台支持相机；`UNOBSERVABLE`、`NO_ALERT`、`TIMEOUT`、`ERROR` 均留空。
- `localization_ms` 为确认到定位结果发布的毫秒数；生产流水线在 `fire_monitoring.alerts` 日志中按告警 ID 记录。独立几何实验则以提交观测到收到结果为口径。只填实际测得值；未告警、没有计时或超时无结果时留空。用 `evidence_id` 关联告警 ID、录像段或几何输入，证据不上传 Git。
- `result.json` 保留分母、状态计数、成功率、按启用相机数和条件分组的成功轮次水平/高度/三维误差与耗时。没有成功时误差为 `null`，而不是零。另导出 `successful-estimates.csv` 及其按**实际支持相机数**绘制的误差图，只用于解释成功样本，不用于算成功率。

兼容旧版的成功样本分析：只比较已知真值和成功估计结果，不计算成功率。

CSV 表头：

```text
point_id,camera_count,truth_x_m,truth_y_m,truth_z_m,est_x_m,est_y_m,est_z_m
```

坐标单位是米。`camera_count` 至少为 2。

```bash
python -m experiments.localization_error --csv 测量.csv --out docs/experiments/日期-localization
python -m experiments.localization_error --synthetic --out docs/experiments/2026-11-15-localization
```

`--synthetic` 用 `triangulate` 在已知点上加像素噪声，把生成的表写到输出目录的 `input.csv`，再算误差。图和 JSON 标明合成数据。

输出 `result.json`、`error-by-cameras.png` 和同名 SVG。

现场验收优先用上面的 `--attempts`。不要为了凑数点火。

## 云台自标定和弹道补偿

三组都用 `solve_aim` 反解，不再按视线把喷嘴对准目标：

- 人工卷尺位姿，加上测量噪声，再用配置里的名义速度和阻力。
- 激光自标定得到的位姿，仍用名义速度和阻力。
- 激光自标定的位姿，加上试喷落距拟合出的速度和阻力。

上一版里自标定的命中误差比人工位姿更大（0.74 m 对 0.64 m）。那两组都按视线瞄准，没有弹道。自标定把射线对准目标之后，重力造成的落差全部变成脱靶；人工位姿的仰角偏差有时反而补上一点。不是自标定把位姿标坏了。

生成和反解不是同一个无噪声模型。生成用 `integrate` 的二次阻力，阻力系数是名义值的 2 倍，每次出水还有速度抖动，落点再加射流破碎。反解只用系统的 `solve_aim` 和 `fit_drag`。激光点坐标带三角化噪声，执行角度带步距取整和回差。8 个随机种子。图上的误差棒是种子间标准差。JSON 里有均值、P90 和最大值。

参数和取值依据：

| 参数 | 取值 | 依据 |
|---|---|---|
| 人工位置噪声 | 标准差 0.015 m | 约 95% 在 ±3 cm，按卷尺量安装点 |
| 人工角度噪声 | 标准差 1° | 约 95% 在 ±2°，加在三个安装角上 |
| 三角化噪声 | 标准差 0.016 m | `landmark_sigma_px` 为 2，演示相机焦距 430 px，约 3.5 m 处 2/430×3.5 |
| 舵机步距 | 0.01° | `NOMINAL_SCALE` |
| 回差 | ±0.2° | 协议里没有回差，按小型云台齿轮间隙取的固定值 |
| 名义弹道 | 10 m/s，阻力 0.05 | `config.example.json` 的 `suppression.speed` 和 `drag` |
| 生成阻力 | 0.10 | 名义阻力的 2 倍。0.05 不是辨识结果 |
| 出口速度抖动 | 相对标准差 2.5% | 仓库没有压力记录。压力脉动约 5% 时，速度按平方根变化 |
| 射流破碎 | 横侧、竖直各 0.02 m | 二次阻力模型没有这项。仓库没有射流宽度，没有按图改这个数 |
| 试喷俯仰 | 12°、20°、28°、36° | 让落距回到枪口高度，供 `fit_drag` 使用 |

这些数先写死再跑。8 个种子的均值：人工加名义弹道 0.123 m（标准差 0.064 m），自标定加名义弹道 0.110 m（标准差 0.028 m），自标定加试喷弹道 0.046 m（标准差 0.020 m）。自标定没有比人工位姿更差；名义阻力本身是错的，所以前两组的均值接近，自标定主要收紧了种子之间的离散。试喷拟合把阻力从 0.05 拉向生成用的 0.10，误差降到大约 5 cm，不再是无噪声时的 3 mm。收敛曲线从 12 组到 36 组都在 0.05 m 附近，因为 12 组已经把位姿收住，剩下的是速度抖动、破碎和拟合残差。

```bash
python -m experiments.gimbal_ballistics --synthetic --out docs/experiments/2026-11-15-gimbal-ballistics-noise
```

实测落点表：

```text
method,x_m,y_m,z_m,landing_x_m,landing_y_m,landing_z_m
```

`method` 为 `manual`、`self_cal`、`fitted`。激光表：

```text
pan_cdeg,tilt_cdeg,x_m,y_m,z_m
```

至少 12 行。`--manual` 是 `GimbalParams.to_dict()` 的 JSON。实测收敛曲线仍是激光残差，不是弹着点误差。

```bash
python -m experiments.gimbal_ballistics \
  --landings 落点.csv --laser 激光.csv --manual 人工位姿.json \
  --out docs/experiments/日期-gimbal-ballistics
```

输出 `result.json`、`hit-error.png`、`convergence.png` 以及对应的 SVG。

现场：卷尺量云台安装点和三个安装角。激光在不同命令角度打到可三角化的点，记下命令角度和点坐标。试喷用几个俯仰角，量落距。出水试射要批准、灭火器和监护。

## 可信喷射

比较四条路径，喷水半径 0.2 m，定位标准差从 0.05 m 扫到 0.80 m。火点相对估计点按这个协方差抽取。

- 固定点：只喷估计点。
- 固定水平扫射：原来的 `zigzag`，水平标准差固定 0.3 m。
- 协方差二维扫射：第一个落点是均值，后面沿落点平面上协方差的主轴、按喷射半径加点。在 3 个落点的上限里，取得并集覆盖概率最大的点数。覆盖概率和门限用同一个 `prefix_cover_probabilities`。
- 二维扫射加拒喷：同一条路径。并集覆盖概率不低于 `cover_threshold`（0.5）才喷，否则继续观察，用水记 0。

上限 3 个落点来自单次喷射 5 s、最多修正 2 次，没有按这次的曲线改。

80 次抽样：0.05 m 时四条都打中，协方差路径退化为 1 个点。0.10 m 时固定点命中率 0.74、名义覆盖 0.74；协方差路径命中率 0.80、名义覆盖 0.84，用水 3 s，不拒喷。从 0.20 m 起，3 个落点的并集覆盖概率降到 0.33 以下，拒喷比例为 1。不带门限的协方差路径仍喷这 3 个点，命中率高于固定点，但低于 0.5 的阈值。0.80 m 时三条喷水路径的命中率都是 0，拒喷路径用水为 0。

```bash
python -m experiments.trusted_spray --draws 80 --out docs/experiments/2026-11-15-trusted-spray-sigma
```

这是合成数据。输出 `result.json`、`sigma-sweep.png`、`calibration.png` 和对应的 SVG。命中率的误差棒是二项标准误。

现场如果要核对照，只能在批准后的受控小火上做，记录估计坐标、协方差、实际着火点和是否打中。用水时长按水泵日志算。

## 延迟分解

事件表每一行是一轮里的一个阶段。阶段依次是 `capture`、`detect`、`confirm`、`localize`、`aim`、`spray`。时间倒退就退出。

```text
trial,stage,t_s
```

也接受同样字段的 JSON 数组。

```bash
python -m experiments.latency_breakdown --events 事件.csv --out docs/experiments/日期-latency
PYTHONPATH=apps/server/src:apps/inference/src \
  python -m experiments.latency_breakdown --demo --script full \
  --out docs/experiments/2026-11-15-latency
```

`--demo` 播放 P7 合成包里的 `full` 剧本。堆叠图用剧本时钟：采集是 0，检测是检测文件里第一次出现火或烟的时刻，确认、定位、瞄准、出水是对应事件发布时的剧本时间。确认和定位发生在同一帧，这段可以是 0。同一次播放的墙钟在 `wall_clock_s`，定位耗时看这里。示例包是合成数据。

一轮剧本只有一组时间，分位数就等于这组时长。多轮 CSV 才会拉开 P50 和 P90。

输出 `events.csv`（演示模式）、`result.json`、`latency-stack.png` 和 SVG。

现场：从告警事件表或日志里整理成上面的表。采集、检测时间如果日志里没有，就不要估一个数填进去。

## 告警与定位联调（不启用喷水）

[告警轮次表示例](../../experiments/examples/alert_trials.csv) 是虚构数据。复制表头，从测试方案中预录每轮（含没有告警的正样本和没有异常的负样本），另存为本地 CSV：

```bash
python -m experiments.alert_trials --csv 告警轮次.csv --out measurements/alert-trials.json
```

- `trial_id` 每轮唯一；同一原始视频片段或同一次现场事件反复测试，沿用同一 `source_trial_id`，不可算多条独立来源。用 `condition` 区分相机数、阈值、场景和观察窗等设置。预先固定观察截止时间及计分规则，每一行仅跟踪观察窗内第一条告警。
- `label` 由独立标注给出：明火 `FIRE`、烟雾 `SMOKE`、无火烟 `NEGATIVE`。建议第一轮选择单类、单事件的片段，对明火前有烟的长片段按研究问题另行设计，不能只选择触发成功的视频。
- `alert_class` 为实际首个应用告警的类别，未告警记作 `NONE`，并留空 `alert_id` 和 `alert_s`；若是有告警但类别错，填实际类别。烟雾或未告警的定位状态是 `NOT_APPLICABLE`。明火告警定位记 `ESTIMATED`、`UNOBSERVABLE` 或届时没有定位回执的 `NO_RESULT`。
- 同一行的各时刻均为秒，必须来自同一时钟和原点：`replay` 表示同一回放轴，`monotonic` 表示同一实测单调时间轴。必须记录 `end_s`；只填写可核对的事件开始、检测结果、确认、应用首报和定位回执时间。缺失留空，不填零。现有 Windows 服务在 `runtime/logs/server.err.log` 按告警 ID 记录确认到首报和定位回执的**经过时长**。如只知道这两段，另用 `monotonic` 诊断条件，以确认时为 0，把这些毫秒除以 1000，再填 `alert_s`、`localize_s`，不要拼入回放秒数。首报是服务发布应用事件，不是浏览器渲染、短信送达或单帧推理时长。
- JSON 按条件和时钟分组：报告正负样本分母、漏报、告警类别错误、干扰误报及定位状态；P50/P95 和样本数只用类别正确且有完整时间对的轮次。测单帧推理另记硬件、输入尺寸、处理路数及是否计入预处理/后处理。验收阈值及计时起点以获批任务书为准，不默认用历史草稿的数值。

原有六阶段 `experiments.latency_breakdown` 保留给有完整步骤的记录，不用于首次关闭执行器的联调。

## 告警后视觉研判配对评测

先冻结一批已独立标注的事件，包括明火、烟雾和无火干扰（反光、屏幕、蒸汽等），固定训练来源排除条件和观察窗口。同一事件所有视角及其衍生图共用一个 `source_trial_id`；切换模型或提示词对照时尽量使用同一份证据包。录入或复核研判输出时不要看测试真值。没有告警的轮次留在基础表，不假设它能进入研判。仅使用有权限的片段；配置外部服务前，确认允许把这批证据交给该服务。

使用[基础告警表](../../experiments/examples/review_base_alerts.csv)加[研判表](../../experiments/examples/review_trials.csv)（均为虚构示例）。每条基础首报必须用 `trial_id` 和实际 `alert_id` 匹配一条研判记录；没有调用记 `NOT_RUN`，不能省掉。调用后记录 `evidence_id`、服务商、模型、提示词版本以及结果。失败或超时分别记 `FAILED`、`TIMEOUT` 并留空结论。成功记录：

- `FIRE` / `SMOKE`：输出有明确明火 / 仅烟雾证据。两者都确认则记 `FIRE`。
- `EXPLICIT_BENIGN`：研判有明确证据判定为无火干扰。不能根据空列表、看不清、默认级别或服务失败推断；当前输出无法支持明确否定时记 `UNKNOWN`。
- `UNKNOWN`：请求成功，但证据不足、结论含混或无法分类。它不等于正确排除，也不等于明确降级。
- `alert_to_review_s`：使用同一实际时钟从应用首报到研判回执的经过秒数，可留空；不能用媒体时间轴减实际时钟。示例里的耗时只是占位。

```bash
python -m experiments.review_trials --alerts field/alerts.csv --reviews field/reviews.csv --out field/review-summary.json
```

同一结果文件分别报告首报漏报、类别错及干扰误报，以及在**已告警**事件里研判的正确排除、把真实火/烟判成干扰、把明火降为烟雾、未知、失败、超时和成功回执的耗时。降级率和排除率的分母含各自已告警但没有成功结论的轮次，避免只对成功响应挑样本。按条件和研判版本分组；测试不同版本时可对同一基础表分别运行，不把重复片段算独立事件。程序只统计，不自动调用模型、不关闭告警或输出硬件命令。这里的“降级／排除”是研究评分，不是自动消警。

## 视觉研判评测

本节脚本是单图组件对照。下文的误报/漏报名词仅指对标注图片的研判，不是初始告警的事件级指标。端到端验证见[现场记录和评价边界](../runbooks/product-delivery.md#现场记录和评价边界)。

清单：

```text
path,label,scene
```

`scene` 可以省略，省略时按教室。`label` 为 A、B、C、D、E、F 或 `误报`。

两种做法。直接询问走 Chat Completions 的 `json_object`，让模型返回类别和灭火剂。证据加规则使用现行 DeepSeek 研判客户端和 `fire-evidence-v4`，类别由 `classify` 和 `config/fire_rules.json` 决定。规则表目前没有从画面证据单独推出 C 类的条目，这类样本会记成类别错误。

不安全建议指真实类别是 E、F、B、D 时仍建议用水或直流水。误报率的分母是标成误报的样本，漏报率的分母是其余样本。没有单价时费用是 null，不填一个市价。

```bash
python -m experiments.qwen_eval \
  --manifest experiments/examples/qwen_manifest.csv \
  --fixtures experiments/examples/qwen_fixtures.json \
  --out docs/experiments/2026-11-15-qwen-fixture
```

真实调用只在本机手动跑。密钥读 `config.json` 的 `llm.api_key`，程序不打印它。图片路径相对清单所在目录。

```bash
python -m experiments.qwen_eval \
  --manifest 标注.csv --live --config config.json \
  --price-per-million 0 \
  --out /tmp/qwen-eval
```

不要把真实调用的 `result.json` 提交进仓库。`docs/experiments/2026-11-15-qwen-fixture` 只是固定假响应，用来确认脚本和规则表接得上，不是评测结论。

## NIST 热释放速率

读 1 秒间隔的热释放 CSV，以及火焰高度序列。高度序列表头为 `time_s,height_m`，可以带 `diameter_m`，否则用 `--diameter-m`。NIST 导出的表认 `Time (s)` 和 `Heat Release Rate (kW)`。热释放用现有的 Heskestad 公式从火焰高度和直径反算，增长档位和到达阈值的时间用现有的 t² 拟合。序列后段如果在衰减，拟合用上升最陡的 20 秒，再交给原来的函数。

```bash
python -m experiments.nist_hrr --synthetic --out docs/experiments/2026-11-15-nist-hrr
python -m experiments.nist_hrr --hrr 试验.csv --flames 火焰.csv --diameter-m 0.30 \
  --out docs/experiments/日期-nist-hrr
```

也可以对裁剪后的视频量高度：`--video 火焰.mp4 --px-per-m 像素每米 --diameter-m 池径`。画面里要只有火焰，亮区从下到上的跨度除以 `px-per-m`。NIST 页面上带热释放曲线的延时视频不能直接拿来量。

没有热释放文件、也没有 `--synthetic` 时退出。数据不要放进 git。有视频的试验和下载方式见 [nist-fcd.md](nist-fcd.md)。

输出 `result.json`、`hrr.png` 和 SVG。JSON 不重复存放整条曲线，曲线在图里。
