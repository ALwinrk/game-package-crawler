游戏采集诊断 2.0 轻量版 · Windows x64
仅限独立诊断，不修改正式版、原扩展、代理设置或数据库。

准备
1. 请先关闭正式版。把整个 ZIP 解压成一个新文件夹 Diagnostic2，直接放在正式版 GamePackageCrawler.exe 所在目录下。请勿覆盖旧扩展。
   示例 E:\game-package-crawler\Diagnostic2\GameCrawler-Diagnostic2.exe
   正式版浏览器应位于 E:\game-package-crawler\chromium\chrome.exe 或 chrome-headless-shell.exe。
   如没有这个文件夹，先正常启动正式版一次并关闭。方式 1 找不到时会明确标未测。
2. 在 Chrome 地址栏打开 chrome://extensions/ ，开启开发者模式，点击“加载已解压的扩展程序”，选择 Diagnostic2 下的 TestExtension 文件夹，将“游戏诊断 2”固定。原扩展无需重新配对。
3. 保持 Clash 节点与系统代理不变。双击 GameCrawler-Diagnostic2.exe，按回车全测。
4. 看到等待提示后在 120 秒内点击“游戏诊断 2”图标一次。RUN 表示运行中，OK 表示结果已经传完，不表示站点一定成功。无需打开任何站点。随后浏览器测试自动进行。方式 3 会短暂显示独立窗口，请不要手动操作。
5. 等到“结束”。将同目录新生成的 诊断报告2-时间.txt 发回，注明当前节点地区即可。请不要发 DiagnosticProfile。测试后可卸载测试扩展，关闭程序后可删除专用目录。

方式与范围
按回车顺序为 4、1、2、3。输入 123 可先运行三种浏览器测试，输入 4 可单独补测扩展。也可输入 1、2 或 3 单测。
1 正式版自带 Chromium 临时无头。只认正式版路径，优先使用 headless shell。
2 独立无头持久化。先找完整 Chromium，再找系统 Chrome，复用本工具专属 DiagnosticProfile。首次运行是新环境。
3 有窗口对照。和 2 使用同一浏览器程序，采用临时环境。
4 Chrome 扩展 Service Worker 直接 fetch，不携带网站 Cookie，不创建采集标签页，不执行网站 JS。仅在点击后与本机 127.0.0.1:17862 通信，页面仅在内存解析。ERR 时确认 EXE 在等待、端口未被占用、扩展权限已允许，然后选 4 单测。
每种方式各 10 项。Combo 最近更新、游戏分类，Pure 中文和国际更新榜。三个站点入口各有 com.garena.ffvn 搜索和独立详情。列表版本统计不含详情补查。报告区分精确匹配、无结果、页面异常及受限。
每个固定地址各测一次，不自动重试。403 只记录本项，429 暂停当前方式内该域名的剩余测试。不要反复运行。若出现验证不需要操作。
端口可连接不代表实际出口。扩展沿用 Chrome 网络设置；浏览器模式读取 Windows 静态 HTTP 代理或环境代理，不解析 PAC。
报告不保存原始页面、代理密码或 Cookie。程序不自动上传。预计数分钟，网络超时可能更长。
