<#
.SYNOPSIS
    在本机 TeamCity 上创建「本地测试 (pytest)」构建配置，并可选触发一次构建。

.DESCRIPTION
    幂等脚本：项目 / 构建配置 / 参数 / 两个构建步骤都是「有则跳过」，重复运行不会重复创建。

    构建配置不挂 VCS 根，而是由步骤脚本 cd 到工作副本直接跑，原因见仓库 README「测试与持续集成」。
    因此本脚本适合「本机自托管 CI」：不依赖外网，也不占用第三方 CI 额度。

.NOTES
    默认运行环境：PowerShell 7.x（pwsh）。
    本文件以 UTF-8 with BOM 保存，因此 Windows PowerShell 5.1 也能解析
    （5.1 会把无 BOM 的 UTF-8 当 GBK 读，中文注释会把语法拆坏）。

    前置条件：
      1. TeamCity 服务端已启动且 http://127.0.0.1:8111 可访问；
      2. 构建 agent 已上线（建议装成服务，见 README）。

.EXAMPLE
    pwsh -File .\ci\teamcity_setup.ps1 -Trigger

.EXAMPLE
    # 指定别的工作副本与 TeamCity 安装目录
    pwsh -File .\ci\teamcity_setup.ps1 -RepoDir D:\work\bukaopu -TeamCityHome D:\TeamCity
#>
[CmdletBinding()]
param(
    [string]$BaseUrl = 'http://127.0.0.1:8111',
    [string]$TeamCityHome = 'C:\TeamCity',
    # 不传则取本脚本所在目录的上一级，即仓库根
    [string]$RepoDir,
    [string]$ProjectName = 'Huawei ICT Academy',
    [string]$ProjectId = 'HuaweiICTAcademy',
    [string]$BuildTypeId = 'HuaweiICTAcademy_LocalPytest',
    [switch]$Trigger
)

$ErrorActionPreference = 'Stop'

if (-not $RepoDir) {
    $RepoDir = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
}
if (-not (Test-Path (Join-Path $RepoDir 'pyproject.toml'))) {
    Write-Host "警告：$RepoDir 下没有 pyproject.toml，构建步骤会失败。" -ForegroundColor Yellow
}

function Write-Step {
    param([string]$Text)
    Write-Host "== $Text" -ForegroundColor Cyan
}

# ---------- 1. 端口预检 ----------
# 不要用 Invoke-WebRequest 探 /app/rest/server：匿名访问返回 401，
# 而 Windows PowerShell 5.1 遇 401 会抛异常，会把「服务正常」误判成「没起来」。
function Test-TcpPort {
    param([string]$Target, [int]$Port, [int]$TimeoutMs = 3000)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect($Target, $Port, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne($TimeoutMs)) { return $false }
        $client.EndConnect($iar)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

$uri = [System.Uri]$BaseUrl
if (-not (Test-TcpPort -Target $uri.Host -Port $uri.Port)) {
    Write-Host "连不上 $BaseUrl —— TeamCity 服务端没起来。" -ForegroundColor Yellow
    Write-Host "管理员 PowerShell 执行：Start-Service TeamCity（首次启动需 3 分钟以上）" -ForegroundColor Yellow
    exit 1
}

# ---------- 2. 超级用户令牌 ----------
# 每次服务端启动都会在日志里写一条新令牌。用法是「空用户名 + 令牌当密码」的 Basic 认证；
# Bearer 只在配置了访问令牌（Token-Auth）时才可用，这里两种都试。
$logPath = Join-Path $TeamCityHome 'logs\teamcity-server.log'
if (-not (Test-Path $logPath)) { throw "找不到 TeamCity 日志：$logPath" }
$match = Select-String -Path $logPath -Pattern 'Super user authentication token: (\d+)' | Select-Object -Last 1
if (-not $match) { throw "日志里没有超级用户令牌：$logPath" }
$token = $match.Matches[0].Groups[1].Value
Write-Host "令牌已取到（$($token.Length) 位，取自日志最后一条）" -ForegroundColor Green

$basic = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(':' + $token))
$candidates = @(
    @{ Authorization = "Basic $basic"; Accept = 'application/xml' },
    @{ Authorization = "Bearer $token"; Accept = 'application/xml' }
)

$script:headers = $null
$server = $null
foreach ($cand in $candidates) {
    try {
        $server = Invoke-RestMethod -Uri "$BaseUrl/app/rest/server" -Headers $cand -TimeoutSec 20
        $script:headers = $cand
        break
    } catch {
        continue
    }
}
if (-not $server) {
    Write-Host '令牌认证失败（401）。服务端刚重启过的话令牌会换新，重跑本脚本即可。' -ForegroundColor Yellow
    exit 1
}
Write-Host "TeamCity $($server.server.version) @ $BaseUrl" -ForegroundColor Green

function Invoke-TC {
    param([string]$Method, [string]$Path, [string]$Body)
    $req = @{
        Uri         = "$BaseUrl$Path"
        Method      = $Method
        Headers     = $script:headers
        TimeoutSec  = 60
    }
    if ($Body) {
        $req['Body'] = [Text.Encoding]::UTF8.GetBytes($Body)
        $req['ContentType'] = 'application/xml; charset=utf-8'
    }
    return Invoke-RestMethod @req
}

function Try-Invoke {
    param([string]$What, [string]$Method, [string]$Path, [string]$Body)
    try {
        $null = Invoke-TC -Method $Method -Path $Path -Body $Body
        Write-Host "  [ok]   $What"
        return $true
    } catch {
        $detail = $_.ErrorDetails.Message
        Write-Host "  [skip] $What -> $($_.Exception.Message)" -ForegroundColor DarkYellow
        if ($detail) { Write-Host "         $(($detail -replace '\s+', ' '))" -ForegroundColor DarkYellow }
        return $false
    }
}

# ---------- 3. 项目 ----------
# TeamCity 2026.2 建项目的元素名是 newProjectDescription（旧的 newProject 会报 JAXB UnmarshalException）
Write-Step "项目 $ProjectId"
$projXml = '<newProjectDescription name="' + $ProjectName + '" id="' + $ProjectId + '" parentProjectId="_Root"/>'
$hasProject = $false
try { $null = Invoke-TC -Method GET -Path "/app/rest/projects/id:$ProjectId"; $hasProject = $true } catch { }
if ($hasProject) {
    Write-Host '  已存在，跳过'
} else {
    Try-Invoke '创建项目' -Method POST -Path '/app/rest/projects' -Body $projXml | Out-Null
}

# ---------- 4. 构建配置 ----------
Write-Step "构建配置 $BuildTypeId"
$btXml = '<buildType name="本地测试 (pytest)" id="' + $BuildTypeId + '"><project id="' + $ProjectId + '"/></buildType>'
$hasBuildType = $false
try { $null = Invoke-TC -Method GET -Path "/app/rest/buildTypes/id:$BuildTypeId"; $hasBuildType = $true } catch { }
if ($hasBuildType) {
    Write-Host '  已存在，跳过'
} else {
    Try-Invoke '创建构建配置' -Method POST -Path '/app/rest/buildTypes' -Body $btXml | Out-Null
}

# ---------- 5. 参数：工作副本路径 ----------
Write-Step "参数 repo.dir = $RepoDir"
$paramXml = '<property name="repo.dir" value="' + $RepoDir + '"/>'
Try-Invoke '写参数' -Method PUT -Path "/app/rest/buildTypes/id:$BuildTypeId/parameters/repo.dir" -Body $paramXml | Out-Null

# ---------- 6. 构建步骤 ----------
Write-Step '构建步骤'
$existing = $null
try {
    $existing = Invoke-TC -Method GET -Path "/app/rest/buildTypes/id:$BuildTypeId/steps"
} catch {
    Write-Host "  查询步骤失败：$($_.Exception.Message)" -ForegroundColor DarkYellow
}
$stepCount = 0
if ($existing -and $existing.steps -and $existing.steps.step) { $stepCount = @($existing.steps.step).Count }

if ($stepCount -eq 0) {
    # 脚本内容要塞进 XML 属性：先转义特殊字符，再把换行换成 &#10;
    # （XML 属性里的真实换行会被规范成空格，只有字符引用能保住多行）
    # 另外 cmd 脚本里不要写中文：TeamCity 落盘的临时 .cmd 编码不一定是 GBK。
    function ConvertTo-XmlAttr {
        param([string]$Text)
        $escaped = $Text -replace '&', '&amp;' -replace '<', '&lt;' -replace '>', '&gt;' -replace '"', '&quot;'
        return ($escaped -replace "`r?`n", '&#10;')
    }

    $installScript = ConvertTo-XmlAttr ((@(
        'cd /d "%repo.dir%"',
        'if not exist pyproject.toml (',
        '  echo [FAIL] pyproject.toml not found in %repo.dir%',
        '  exit /b 1',
        ')',
        'uv --version',
        'uv sync --frozen'
    )) -join "`n")

    $testScript = ConvertTo-XmlAttr ((@(
        'cd /d "%repo.dir%"',
        'uv run pytest -q'
    )) -join "`n")

    # 静态门禁：安全/质量扫描 + 依赖漏洞。基线已清零，任何一条命中都让构建变红。
    # P2 / S2-19：扫描工具锁版本，避免每次 CI 解析到不同的新包（供应链可复现）。
    # ruff 的规则集与忽略项写在 pyproject.toml（[tool.ruff.lint]），这里不重复配置。
    $lintScript = ConvertTo-XmlAttr ((@(
        'cd /d "%repo.dir%"',
        'uv run --with ruff==0.14.4 ruff check',
        'if errorlevel 1 (',
        '  echo [FAIL] ruff found issues',
        '  exit /b 1',
        ')',
        'echo [OK] ruff clean'
    )) -join "`n")

    # pip-audit 默认审计当前环境（uv run 会把 pip-audit 装进项目 venv 的临时环境），
    # 需要能访问 PyPI/OSV；离线机器上这一条会失败，属预期（门禁本来就要求联网）。
    $auditScript = ConvertTo-XmlAttr ((@(
        'cd /d "%repo.dir%"',
        'uv run --with pip-audit==2.10.1 pip-audit',
        'if errorlevel 1 (',
        '  echo [FAIL] pip-audit reported vulnerabilities or failed',
        '  exit /b 1',
        ')',
        'echo [OK] no known vulnerabilities'
    )) -join "`n")

    $step1 = '<step name="安装依赖" type="simpleRunner"><properties>' +
             '<property name="use.custom.script" value="true"/>' +
             '<property name="script.content" value="' + $installScript + '"/>' +
             '<property name="teamcity.step.mode" value="default"/>' +
             '</properties></step>'

    $step2 = '<step name="跑测试" type="simpleRunner"><properties>' +
             '<property name="use.custom.script" value="true"/>' +
             '<property name="script.content" value="' + $testScript + '"/>' +
             '<property name="teamcity.step.mode" value="default"/>' +
             '</properties></step>'

    $step3 = '<step name="静态门禁（ruff）" type="simpleRunner"><properties>' +
             '<property name="use.custom.script" value="true"/>' +
             '<property name="script.content" value="' + $lintScript + '"/>' +
             '<property name="teamcity.step.mode" value="default"/>' +
             '</properties></step>'

    $step4 = '<step name="依赖漏洞（pip-audit）" type="simpleRunner"><properties>' +
             '<property name="use.custom.script" value="true"/>' +
             '<property name="script.content" value="' + $auditScript + '"/>' +
             '<property name="teamcity.step.mode" value="default"/>' +
             '</properties></step>'

    Try-Invoke '步骤：安装依赖' -Method POST -Path "/app/rest/buildTypes/id:$BuildTypeId/steps" -Body $step1 | Out-Null
    Try-Invoke '步骤：跑测试' -Method POST -Path "/app/rest/buildTypes/id:$BuildTypeId/steps" -Body $step2 | Out-Null
    Try-Invoke '步骤：静态门禁' -Method POST -Path "/app/rest/buildTypes/id:$BuildTypeId/steps" -Body $step3 | Out-Null
    Try-Invoke '步骤：依赖漏洞' -Method POST -Path "/app/rest/buildTypes/id:$BuildTypeId/steps" -Body $step4 | Out-Null
} else {
    Write-Host "  已存在 $stepCount 个步骤，跳过" -ForegroundColor DarkYellow
}

# ---------- 7. 触发构建 ----------
if ($Trigger) {
    Write-Step '触发构建'
    $agentDoc = Invoke-TC -Method GET -Path '/app/rest/agents?locator=authorized:true'
    if (-not $agentDoc.agents.agent) {
        Write-Host '  当前没有已授权的 agent，构建会一直排队。先启动 agent（建议装成服务）。' -ForegroundColor Yellow
    }
    $queueXml = '<build><buildType id="' + $BuildTypeId + '"/></build>'
    # 队列响应用 JSON 取，XML 反序列化后属性取值不稳定，容易打印出空的 buildId
    $jsonHeaders = @{ Authorization = $script:headers.Authorization; Accept = 'application/json' }
    $queued = Invoke-RestMethod -Uri "$BaseUrl/app/rest/buildQueue" -Method POST -Headers $jsonHeaders `
        -ContentType 'application/xml; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($queueXml))
    Write-Host "  已入队：buildId=$($queued.id) state=$($queued.state)" -ForegroundColor Green
    Write-Host "  看板：$BaseUrl/buildConfiguration/$BuildTypeId"
}
