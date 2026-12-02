# 前台电脑定时采集

前台电脑通过 RTSP/TCP 读取酒店局域网内的摄像头，按巡检计划向栖鉴服务器上传 JPEG 画面。点位配置、图片分析、证据、报告和整改都在服务器上。采集端主动连接服务器，酒店路由器无需开放摄像头端口。

## 启用服务器

1. 更新服务器上的栖鉴应用，确认已配置云端视觉 API（HOTEL_VISION_PROVIDER=remote、HOTEL_VISION_API_BASE、HOTEL_VISION_MODEL、HOTEL_VISION_API_KEY）。在部署账户的终端执行 `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` 生成该门店的专用采集密钥。
2. 在现有 `~/qijian/config/service.env` 中设置 `HOTEL_PATROL_CAPTURE_MODE=frontdesk` 和 `HOTEL_COLLECTOR_TOKEN=<生成的密钥>`，保持文件权限为 0600。保留现有 HTTPS 门店入口及用于解密点位的 `HOTEL_CREDENTIAL_KEY`，执行 `systemctl --user restart qijian.service`。
3. 在工作台进入「摄像头巡检 → 添加点位」，填写前台电脑可访问的 RTSP 地址，设置场景和间隔。已有点位直接沿用。模式设置对这台服务器管理的全部点位生效。

### 一台服务器接入多家酒店

在服务账户的环境文件中设置 `HOTEL_PATROL_CAPTURE_MODE=frontdesk`，使用 `HOTEL_COLLECTOR_TOKENS` 替换单店的 `HOTEL_COLLECTOR_TOKEN`。该变量是一个 JSON 对象，键为稳定的酒店标识（例如“001酒店”），值为该酒店专用的随机密钥。为每家酒店分别执行上面的密钥生成命令，并将生成值填入环境文件。示例使用占位文字：

```sh
HOTEL_PATROL_CAPTURE_MODE=frontdesk
HOTEL_COLLECTOR_TOKENS='{"001酒店":"替换为第一家酒店的随机密钥","湖滨酒店":"替换为第二家酒店的随机密钥"}'
```

重启服务器。各酒店采集端填写同一个 HTTPS 应用地址，只使用本店密钥。服务器根据凭据决定任务归属；主机名、摄像头内网 IP 和采集端提交的酒店名都不参与授权。轮换密钥时保留酒店标识，并更新对应前台。新增酒店时扩展映射并重启。多店模式下，仅已分配到对应酒店的点位会下发。

进入目标酒店，在「添加点位」核对所属酒店，批量添加时整批归入同一家酒店。两家酒店可以录入相同的点位名与 RTSP 地址。同一酒店内的重复视频流会提示冲突。点位台账、巡检记录和待整改列表均可按酒店筛选，报告保留采集当时的归属。升级前的点位和历史报告显示为「未分配酒店」，可编辑旧点位分配酒店，已有报告链接仍可使用。浏览器工作台按酒店登录并校验岗位权限，跨店操作时从顶部切换至目标酒店。账号创建、历史入口和分店数据目录见[多酒店工作台](../../多酒店工作台.md)。

## 启动前台程序

1. 将 `HotelCameraCollector.exe` 复制到 Windows 64 位前台电脑的固定目录。双击启动，输入栖鉴的 HTTPS 应用地址，例如 `https://hotel.example/qijian/`，再输入采集密钥。地址必须包含实际部署的应用路径。本机联调地址为 `http://127.0.0.1:8765`。
2. 首次配置会用 Windows 当前账户的 DPAPI 加密保存到 `%LOCALAPPDATA%\HotelCameraCollector\connection.bin`。保持采集窗口运行，可最小化。要在该账户登录后自动运行，可把程序的快捷方式放到 `shell:startup`。更新地址或轮换密钥时，从终端运行 `.\HotelCameraCollector.exe --configure`。
3. 在工作台点「立即巡检」。采集窗口显示上传成功和巡检编号后，在「最近报告」查看证据、采集时间及分析结果。检查多点位时，也可在「巡检记录」查看历史。

常规点位每次抓一帧。需要判断双手递物的场景最多抓三帧，目标间隔 0.5 秒。服务器按原有场景标准分析。前台采集模式只做定期抓拍；持续举手仪容检查需要服务器直连模式。可将 `HOTEL_PATROL_CAPTURE_MODE` 改为 `server` 并重启来恢复直连。

程序空闲时每 3 秒询问到期点位。服务器不可达时会自动重连，离线期间无法领取新任务或补拍过去的画面。抓帧在独立进程运行，每次超过 30 秒会终止，并重新连接摄像头重试一次；仍失败则向服务器回报，保留上传重试时间，避免解码卡住后拖垮后续点位。已抓取的画面在本轮 120 秒有效期内保存在内存中，临时上传失败会重试。服务器按采集编号去重。采集超时或设备无法抓帧时，可在点位的最近巡检中查看结果，修复后可点「立即巡检」。此修复需同时更新前台采集端源码或重新构建并更换采集程序。

## 从源码运行或构建

在 Windows 的本目录运行以下 PowerShell 命令。使用 Python 3.12 x64。仅从源码运行时需要安装 Python 和下列依赖。

```powershell
$collectorEnv = Join-Path $env:LOCALAPPDATA 'HotelCameraCollector\venv'
python -m venv $collectorEnv
& "$collectorEnv\Scripts\python.exe" -m pip install -r requirements.txt
& "$collectorEnv\Scripts\python.exe" collector.py
```

构建与上述发布文件相同的单文件程序时，在本目录执行以下命令，分发输出的 `HotelCameraCollector.exe`。前台电脑无需安装 Python、视觉模型或栖鉴服务器。

```powershell
& "$collectorEnv\Scripts\python.exe" -m pip install pyinstaller==6.22.3
$buildDir = Join-Path $env:TEMP 'HotelCameraCollector-build'
& "$collectorEnv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --console --name HotelCameraCollector --collect-all av --distpath ../../dist-local-collector --workpath "$buildDir\work" --specpath "$buildDir\spec" collector.py
```

无人值守运行可通过进程环境同时提供 `HOTEL_COLLECTOR_SERVER` 和 `HOTEL_COLLECTOR_TOKEN`。使用 `--once` 可检查连接，并在有到期点位时完成一轮采集。现场验收需核对前台到摄像头的 RTSP 账号和网络、到服务器的 HTTPS 证书和路径、服务器视觉 API 配置及实际取景是否满足检查所需。

管理员也可在[多酒店工作台的 SSH 设置](../../多酒店工作台.md#ssh-连接前台主机)中连接前台主机，通过按酒店验证的隧道收发采集任务和图片。

## Linux 前台与 Windows 工作台联调

Linux 前台可将采集程序配置为用户级服务，使用本店密钥领取任务。新增点位默认使用前台配置的 `HOTEL_CAMERA_INTERFACE`，已单独指定网卡的点位沿用自身配置。若服务命名为 `hotel-camera-collector.service`，可用 `systemctl --user status hotel-camera-collector.service` 检查运行状态。

Windows 临时承载服务器时，可使用 `desktop_bridge.py` 建立 SSH 隧道，只转发领取任务和提交结果两个接口。Windows 需保持开机、账户已登录且后端可达。桥接程序可按配置的酒店和点位将回传 JPEG 另存至指定目录，例如「摄像头回传／酒店／采集主机／点位」。当前用户的采集密钥映射可通过 DPAPI 保存在数据目录的 `collector-tokens.dpapi`。显式指定的 `HOTEL_PATROL_CAPTURE_MODE` 优先于本机保存的模式。切换到云服务器时，将前台的连接地址更新为正式 HTTPS 应用地址，并配置对应的本店密钥。

## 独立定时抓拍（备用）

独立模式使用本机已登记的点位与网卡。可将用户级 systemd 定时器 `hotel-camera-still.timer` 设为每 10 分钟调用一次 `spool.py capture`。开启用户 linger 后，前台重启和退出 SSH 均可继续运行。可用 `systemctl --user list-timers hotel-camera-still.timer` 查看下次执行时间，用 `journalctl --user -u hotel-camera-still.service` 查看抓拍结果。

Windows 接收端可由计划任务定时运行，通过 SSH 检查待回传照片。接收端验证 JPEG 和 SHA-256，将图片写入 `receiver.json` 的 `output` 目录，确认后前台才清除缓存。多店归档时按「酒店／采集主机／点位」指定输出目录，调整目录只影响后续回传。接收端离线时，图片保存在前台的 `~/.local/share/hotel-camera-collector/outbox/<点位编号>/`。前台磁盘剩余空间低于 2 GB 时暂停写入新照片。

切换到工作台调度时，可在前台执行 `systemctl --user disable --now hotel-camera-still.timer` 暂停独立定时器，避免重复抓拍。要恢复独立抓拍，执行 `systemctl --user enable --now hotel-camera-still.timer`。Windows 接收任务可继续收完已缓存的照片。
