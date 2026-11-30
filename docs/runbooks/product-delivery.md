# 智能火情监控成品路线与验收

目标是交付能在真实场地运行的科研原型：四路实况、明火定位与不确定范围、烟雾告警、可独立关闭的视觉大模型、经单独校准和现场验收的执行器。它不是已获认证的消防设施，不替代场地既有的消防系统。软件合并和现场验证分别记录，未现场验证的能力不能算交付。

| 阶段 | 交付内容 | 验收证据 |
| --- | --- | --- |
| 1. 四路实况 | 可复装的 Windows 部署，四路 MF200 同时采集；加载用户自己的模型，权重不入 Git；区分摄像头、模型和告警服务故障 | 清洁安装或另一机器复装记录，四路连续运行记录，一路掉线/恢复与程序重启结果 |
| 2. 实况明火定位 | 一块可取走的标定板；不输入相机高度或间距；短时等待后到帧、超时后用现有的有效视角；热图表示空间不确定性，烟只报不定位 | 用独立已知坐标的目标验证不同高度与位置；记录双摄/四摄、单路遮挡、帧迟到、搬机重标前后的位置误差、有效率、响应时间 |
| 3. 视觉研判 | 以已定位证据辅助研判；原因是有图像依据的候选，信息不足报未知。LLM 关闭或超时不影响基础告警 | 基础检测单独记录事件级误报/漏报和首次告警耗时；研判单独记录误降级、未知/失败比例和结果耗时。测试反光、LED、蒸汽和无火干扰。记录模型版本和样本来源 |
| 4. 实体集成 | 单独验收控制器、急停、输出隔离和设备状态；独立验证场地坐标与装置坐标的匹配；经授权、人员监督的冷水试验先于任何实况联动。LLM 不直接控制真实设备 | 分别记录断连、急停、重启时停止输出的结果，以及经过批准的目标和测试条件下的现场验证。未通过保持关闭 |
| 5. 交付 | 安装说明、固定版本、默认安全配置、错误排查、实验脚本与数据说明，提供回滚方法 | 在干净环境按手册装完，操作者独立完成标定与告警验证，留存测试记录。主分支仅由明确批准后合并 |

## 技术对照

- [OpenCV ChArUco](https://legacy-docs.opencv.org/4.x/da/d13/tutorial_aruco_calibration.html)：继续做实况标定基线。四台能同时看见一块板，不为现有场地引入额外的 ROS 工具。若未来不能共视，再对照 [Kalibr 重叠视野标定](https://github.com/ethz-asl/kalibr/wiki/multiple-camera-calibration)。
- [Lee & Civera，稳健多视角三角化](https://arxiv.org/abs/2008.01258)：对照离群视角、重投影误差、视差和不确定性。已有方法不是论文创新本身。可能的研究贡献是对低成本异步摄像头，在帧迟到、视角缺失与搬机前后做可复现实验。
- [D-Fire](https://github.com/gaia-solutions-on-demand/DFireDataset)：用于检测和困难负例，不能验证四摄空间精度；使用前核查权利与训练/测试是否重叠。

## 实况定位时间窗

确认明火后先发告警。定位工作线程默认额外等最多 250 毫秒（`localization.live_wait_ms`，0 关闭等待），已齐备则立即计算。在前向等待和已有回看时间窗内，检测框与原始画面时间必须对应；每台最终只用一份明火观测。在很短的等待期内保留最近的匹配画面和已经找到的最佳相机组；更新同一相机的画面，不会让已找到的相机组缩水。到时只用已收到的有效相机。凑不齐两路或几何条件不支持时保留不可定位状态，不猜坐标。保存输入观测时间，便于比较等待开关前后二路/四路有效率、位置误差和耗时。初始告警保存的是确认瞬间的证据，与随后补入的定位帧不一定同一时刻。


## Windows 四路身份检查

启动前用仓库的 `scripts/windows/list-cameras.ps1` 列出设备。若 MF200 的友好名称重名，给每路填写不同的 DirectShow alternative name；四路不要填同一个友好名称。依据 [FFmpeg DirectShow 设备说明](https://ffmpeg.org/ffmpeg-devices.html#dshow)，重名且未指定设备序号时默认从第一台取流。


先对每个标识查询实际支持的输入模式，不要假定四台都有同样的分辨率、格式和帧率：

```powershell
.\scripts\windows\list-cameras.ps1 -Device '<这一台的完整 DirectShow alternative name>'
```

没有覆盖项时，USB 继续沿用相机的检测帧率（取整）作为输入帧率。需要把预览和推理解耦时，在本机 `config.json` 的 `cameras.usb_capture_modes` 按页面中的 **流标识** 填配置。例如，若 `cam-a` 的模式表确认支持 1280×720、MJPEG、30 fps：

```json
"cameras": {
  "default_fps": 15,
  "usb_capture_modes": {
    "cam-a": {"fps": 30, "video_size": "1280x720", "codec": "mjpeg"}
  }
}
```

这只是示例，不是推荐所有 MF200 使用这个模式。`fps` 必填；`video_size`、`codec` 可省略。若选择的是已验证的原始格式，用 `pixel_format`（`yuyv422`、`uyvy422` 或 `nv12`）代替 `codec`，不能同时填。相机页面的帧率仍设置 YOLO 采样频率，RTSP 输入不受这些 USB 参数影响。修改后重启流并重新核对画面；采集模式变化可能改变裁切或视场，重新检查标定，分辨率变化必须重标。

启动提示只说明 FFmpeg 进程已发起。先确认每路单独出图，再确认四路同时持续出图。记录 FFmpeg 实际协商的输入尺寸、帧率和格式；查 `runtime/logs/ffmpeg-<流标识>.err.log`（正常日志级别只显示警告，可用单路短测的 `-loglevel info` 看协商信息）。如果单路正常而四路同时失败，先检查 USB 连接拓扑与供电，再用各设备已验证的压缩模式或较低的共同采集规格复测；不以进程号或设备枚举作为可用依据。

给实体机位贴 A–D 标签。标定前依次遮住一台镜头，确认只有对应预览变暗；记录实体编号、设备标识和页面机位。重启或重插后再验证一次，有任一路打不开或映射不一致先排查，不用当前画面标定。第一轮只做实况采集和定位，禁用 LLM、短信和物理输出。检测确认只计实际新采集的画面，调度反复读到同一帧不会再计票，一路停住也不阻塞其余路。现场断开并恢复一路，核对冻结／离线记录和其他预览是否持续。采集时间是主机收到并编码后的时刻，不是摄像头曝光时钟；需要诊断运动目标偏差时，可先用四台都能看到的同一盏灯的开关变化，在实际推流配置下估计相对延迟，单独记录，不当作硬件同步精度。


## 现场记录和评价边界

- 先给每个点位和每次试验编号，先填计划启用的机位和独立测量的真值。每轮结果不管有没有坐标都记一行，按配置启用相机数算定位率，不能把四摄降级成两路支持的结果划进双摄实验。用[轮次表和分析命令](../experiments/README.md#定位误差)生成数据和图，分别保留定位成功率与仅成功时的位置误差。
- 几何验证先用无火的测量靶点：在同一标定坐标系下独立量 XYZ，在各图人工标记同一个目标点，以隔离检测误差；按不同位置和高度测量。用[无火标靶离线工具](../experiments/README.md#无火标靶从原始画面生成轮次-csv)从原图、标定和标注生成轮次 CSV。模型驱动的火情录像回放属于独立端到端验证，不和几何靶点合算。现场数据和证据文件留本地，只发布无敏感信息的验证指标。
- 确认事件即发初始告警并排队发送已启用的短信。用同一批独立按事件标注的正负视频记录基础告警的误报、漏报与首次告警耗时（从标注起始到应用发出告警；无告警须记为漏报而非零耗时）。用[告警轮次表](../experiments/README.md#告警与定位联调不启用喷水)记录，不要求执行器阶段。用同批证据做[告警后视觉研判配对评测](../experiments/README.md#告警后视觉研判配对评测)，报告真实事件被误降级、良性事件被正确辨认、未知或请求失败的比例及从初始告警到研判结果的额外耗时。这些不是初始告警率的变化。仓库归档的 1.80% 是旧阈值 0.25 下对 334 张 COCO 静态背景图的 6 次误检，不是校园的事件级误报率，也不能验证事件级 2% 目标。
- 公开数据按原始来源或试验 ID 分组，避免训练与评测同源。D-Fire 是已用训练源，必须先核查具体划分；[NIST 火灾量热数据库](https://www.nist.gov/laboratories/tools-instruments/fire-calorimetry-database-fcd)可用于核查公共视频的来源，不代表校园部署数据或四摄真值。

## 首次 Windows 联调：与旧版并存

只在**新克隆的目录**运行。普通启动脚本的默认 Compose 项目、端口和绑定目录仍供旧版使用，不要在该目录执行裸的 `docker compose up/down`。

1. 先用 `docker context ls` 确认当前是此机 Docker Desktop，不是远端。再看现有状态：`docker compose ls -a`、`docker ps --format '{{.Names}} {{.Ports}}'`、`docker image ls`。如已有同名组件，检查其挂载，但不要停止或改写它。镜像是 MySQL、MinIO 和初始化用的 MinIO Client；可在接相机前确认缓存是否齐全。
2. 用已有 Python 3.11–3.13 在新目录执行 `py -3.12 scripts/windows/field_profile.py prepare --model '你本机的完整 best.pt 路径'`。默认预检 23306 至 23315，失败可用 `--base-port` 指定另一段。命令拒绝覆盖已存在的配置。它不复制或上传权重，生成本机随机账号口令和独立 Compose 项目，LLM、短信、水泵、控制面板及回放均关闭。
3. 运行 `scripts/windows/install.ps1` 安装或复用依赖，执行 `py -3.12 scripts/windows/field_profile.py check`。预检检查展开后的 Compose 配置：只许独立项目名、独立网桥、只监听本机的对应端口、项目专属 MySQL/MinIO 卷。旧版默认的 `D:/FireMonitoringData` 不应出现在最终挂载中。不把展开配置或本地配置发给别人，其中含密钥。
4. 运行 `scripts/windows/start.ps1`，初始密码从新目录 `config.json` 本机读取。加入四路并核对实体编号后再标定。先运行 `scripts/windows/stop.ps1` 才重新启动；它只关闭此联调项目及新目录登记的应用进程，保留联调数据，不删除卷。如果相机输出分辨率变化，该路从空间计算排除，日志会指出需要重标的相机，基础告警仍保留。

### 推理预检

安装完、接摄像头前，在新目录运行：

```powershell
nvidia-smi
.\.venv\Scripts\python.exe -m fire_monitoring.detection.preflight
.\.venv\Scripts\python.exe -m fire_monitoring.detection.preflight --batch-size 4
```

隔离联调启动脚本也会先做单张检查。它读取本机受信任的 `best.pt`，在配置的 CUDA 设备上实际运行 FP16 张量和与实时检测相同的 YOLO 推理；空检测框也是合法结果。检查没有打开摄像头、启动 Docker 或触发输出。保存通过时的版本信息用于实测记录；这不是速度、准确率或实况持续运行测试。若设备不是 CUDA，明确使用 `model.device = "cpu"`；只需要诊断时可加 `--cpu-only`，它不会写回配置或使之后的启动自动切 CPU。

能运行的 PyTorch 环境不必重装。如果确认新虚拟环境装了 CPU 版、CUDA/PyTorch 版本不匹配，或缺少适用于 GPU 的构建，先检查 NVIDIA 驱动。对于带 RTX 50 系列的 Windows x64，仓库训练交接中的 Python 3.12、Torch 2.8.0+cu128 是可回退重现的基线，**只在此项目的新虚拟环境**尝试：

```powershell
.\.venv\Scripts\python.exe -m pip install torch==2.8.0+cu128 torchvision==0.23.0+cu128 --index-url https://download.pytorch.org/whl/cu128
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m fire_monitoring.detection.preflight
```

参见[训练交接](../training/yolo26s-handoff-2026-11-08.md)、[PyTorch 配套版本](https://pytorch.org/get-started/previous-versions/#v280)及[Blackwell 支持说明](https://pytorch.org/blog/pytorch-2-7/)。不要为了通过预检升级系统或改动旧项目。包下载失败、GPU 驱动不合适、设备不可见或推理失败应分开记录。
