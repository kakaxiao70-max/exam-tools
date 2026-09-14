# 备考工具集（离线 Web）

九个独立备考小工具 + 指挥中心入口。纯静态 HTML/CSS/JS，无需后端。

## 目录

```
index.html          指挥中心（入口）
01-quiz/            刷题工作台
02-wrongbook/       错题本 + 组卷
03-xingce/          行测专项
04-pomodoro/        精力番茄钟
05-checkin/         学习打卡
06-words/           背单词
07-cloze/           闪卡挖空
08-shizheng/        时政热点
09-shenlun/         申论素材
assets/             共享样式
```

## 本机使用

双击 `index.html`，或用浏览器打开该文件。

## 手机 / iPad 使用（推荐部署到 GitHub Pages）

### 方式 A：GitHub Pages（免费，任何设备可访问）

1. 注册 [GitHub](https://github.com)，新建仓库（如 `exam-tools`）。
2. 把本文件夹所有内容上传到仓库根目录（网页拖入，或 git push）。
3. 仓库 **Settings → Pages**：
   - Source: `Deploy from a branch`
   - Branch: `main` / `(root)`
4. 等 1–2 分钟，访问：`https://你的用户名.github.io/仓库名/`
5. iPhone/iPad：Safari 打开 → 分享 → **添加到主屏幕**，像 App 一样用。

> 仓库保持 Public 即可；若设 Private，Pages 需 Pro。

### 方式 B：Vercel / Netlify（更省事）

把整个文件夹拖进 [Vercel](https://vercel.com) 或 [Netlify Drop](https://app.netlify.com/drop)，几秒后得到公网地址。无需 git。

## 跨设备同步数据

各设备的做题记录、错题、单词进度存在**各自浏览器**里，不会自动同步。

手动同步：

1. **电脑**：指挥中心 →「导出备份」得到 `备考工具备份-日期.json`
2. 用微信/网盘/邮件把 JSON 发到手机
3. **手机**：打开同一网站 → 指挥中心 →「导入备份」→ 选该 JSON

建议：以电脑为主力录入，手机侧重复习；换设备前先导出。

## 隐私

- 不请求任何网络账号
- 数据只在浏览器 `localStorage`
- 部署到公网的是**代码**，不是你的做题数据（除非你自己把备份 JSON 传到公开仓库）

## 技术说明

- 无构建步骤、无 npm 依赖
- 已含 `.nojekyll`，避免 GitHub Pages 处理路径出错
- 文件夹名使用 ASCII，减少静态托管路径编码问题
