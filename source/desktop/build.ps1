param(
    [string]$OutputRoot = '',
    [switch]$SkipZip,
    [switch]$Package,
    [string]$ReleaseTag = '20261203'
)
$ErrorActionPreference = 'Stop'
$project = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
if (-not $OutputRoot) { $OutputRoot = Join-Path $project 'dist' }
$name = 'QiyueYijian-1.0.0-win64-' + $ReleaseTag
$destination = Join-Path $OutputRoot $name
if ([IO.Path]::GetFullPath($destination).TrimEnd('\') -eq [IO.Path]::GetFullPath($project).TrimEnd('\')) { throw '输出目录必须与源码目录不同' }
$isOriginal = Test-Path (Join-Path $project 'pdf2zh\build\runtime\python.exe')
if ($isOriginal) {
    $runtimeSource = Join-Path $project 'pdf2zh\build\runtime'
    $dependencySource = Join-Path $project 'pdf2zh\build\site-packages'
    $moduleSource = Join-Path $project 'pdf2zh'
    $assetSourceRoot = Join-Path $env:USERPROFILE '.cache\babeldoc'
    $vendor = Join-Path $project 'work\vendor\webview2'
    $redistributable = Join-Path $project 'pdf2zh\build\无法运行请安装vc_redist.x64.exe'
} else {
    $runtimeSource = Join-Path $project 'runtime'
    $dependencySource = Join-Path $project 'site-packages'
    $moduleSource = Join-Path $project 'app\pdf2zh'
    $assetSourceRoot = Join-Path $project 'assets'
    $vendor = Join-Path $project 'source\webview2-sdk'
    $redistributable = Join-Path $project 'vc_redist.x64.exe'
}
if (-not (Test-Path (Join-Path $vendor 'lib\net462\Microsoft.Web.WebView2.Core.dll'))) {
    $sdkVersion = '1.0.4370.26'
    $sdkArchive = Join-Path $project 'work\vendor\webview2.zip'
    New-Item -ItemType Directory -Force (Split-Path $sdkArchive) | Out-Null
    Invoke-WebRequest "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$sdkVersion/microsoft.web.webview2.$sdkVersion.nupkg" -OutFile $sdkArchive
    Expand-Archive $sdkArchive -DestinationPath $vendor -Force
}
$csc = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (Test-Path (Join-Path $destination 'data-migration.json')) { throw '输出目录含迁移计划，请使用新的发布目录' }
if (Test-Path (Join-Path $destination 'data')) { throw '输出目录含用户数据，请使用新的发布目录' }
New-Item -ItemType Directory -Force $destination | Out-Null
# Distributed bundles use a relative path, never the builder's personal data directory.
[IO.File]::WriteAllText((Join-Path $destination 'data-directory.txt'), "data")
function Copy-Tree([string]$From, [string]$To) {
    & robocopy $From $To /E /NFL /NDL /NJH /NJS /NP /XD __pycache__ .git /XF '*.pyc' '*.pyo' | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "复制失败：$From" }
}
Copy-Tree $runtimeSource (Join-Path $destination 'runtime')
Copy-Tree $dependencySource (Join-Path $destination 'site-packages')
New-Item -ItemType Directory -Force (Join-Path $destination 'app\pdf2zh') | Out-Null
Copy-Item (Join-Path $moduleSource '*.py') (Join-Path $destination 'app\pdf2zh') -Force
Copy-Tree (Join-Path $moduleSource 'skins') (Join-Path $destination 'app\pdf2zh\skins')
Copy-Tree (Join-Path $moduleSource 'skins') (Join-Path $destination 'site-packages\pdf2zh\skins')
Copy-Item (Join-Path $moduleSource '*.py') (Join-Path $destination 'site-packages\pdf2zh') -Force
Copy-Item (Join-Path $PSScriptRoot 'backend.py') $destination -Force
$templateSource = Join-Path $project '术语表模板'
if (Test-Path $templateSource) { Copy-Tree $templateSource (Join-Path $destination '术语表模板') }
foreach ($kind in @('models','fonts','tiktoken')) {
    $assetSource = Join-Path $assetSourceRoot $kind
    if (Test-Path $assetSource) { Copy-Tree $assetSource (Join-Path $destination "assets\$kind") }
}
if (-not (Test-Path (Join-Path $destination 'assets\models\doclayout_yolo_docstructbench_imgsz1024.onnx'))) { throw '缺少版面模型' }
foreach ($dll in @('Microsoft.Web.WebView2.Core.dll','Microsoft.Web.WebView2.WinForms.dll')) {
    Copy-Item (Join-Path $vendor "lib\net462\$dll") $destination -Force
}
Copy-Item (Join-Path $vendor 'runtimes\win-x64\native\WebView2Loader.dll') $destination -Force
$compileArgs = @(('/win32icon:' + (Join-Path $moduleSource 'skins\app-icon.ico')), '/nologo','/target:winexe','/platform:x64','/optimize+',('/out:' + (Join-Path $destination '七月译笺.exe')), '/reference:System.Windows.Forms.dll','/reference:System.Drawing.dll','/reference:System.Web.Extensions.dll',('/reference:' + (Join-Path $destination 'Microsoft.Web.WebView2.Core.dll')),('/reference:' + (Join-Path $destination 'Microsoft.Web.WebView2.WinForms.dll')), (Join-Path $PSScriptRoot 'Desktop.cs'), (Join-Path $PSScriptRoot 'PortableStorage.cs'))
& $csc @compileArgs
if ($LASTEXITCODE -ne 0) { throw '桌面程序编译失败' }
New-Item -ItemType Directory -Force (Join-Path $destination 'source\desktop'),(Join-Path $destination 'licenses') | Out-Null
foreach ($sourceFile in @('Desktop.cs','PortableStorage.cs','backend.py','build.ps1','make_zip.py','使用说明.txt')) {
    Copy-Item (Join-Path $PSScriptRoot $sourceFile) (Join-Path $destination 'source\desktop') -Force
}
$sdkOutput = Join-Path $destination 'source\webview2-sdk'
New-Item -ItemType Directory -Force (Join-Path $sdkOutput 'lib\net462'),(Join-Path $sdkOutput 'runtimes\win-x64\native') | Out-Null
foreach ($dll in @('Microsoft.Web.WebView2.Core.dll','Microsoft.Web.WebView2.WinForms.dll')) {
    Copy-Item (Join-Path $vendor "lib\net462\$dll") (Join-Path $sdkOutput 'lib\net462') -Force
}
Copy-Item (Join-Path $vendor 'runtimes\win-x64\native\WebView2Loader.dll') (Join-Path $sdkOutput 'runtimes\win-x64\native') -Force
Copy-Item (Join-Path $vendor 'LICENSE.txt'),(Join-Path $vendor 'NOTICE.txt') $sdkOutput -Force
Copy-Item (Join-Path $vendor 'LICENSE.txt') (Join-Path $destination 'licenses\WebView2-LICENSE.txt') -Force
Copy-Item (Join-Path $vendor 'NOTICE.txt') (Join-Path $destination 'licenses\WebView2-NOTICE.txt') -Force
Copy-Item (Join-Path $dependencySource 'pdf2zh-1.9.11.dist-info\licenses\LICENSE') (Join-Path $destination 'licenses\PDFMathTranslate-AGPL-3.0.txt') -Force
Copy-Item $redistributable (Join-Path $destination 'vc_redist.x64.exe') -Force
Copy-Item (Join-Path $PSScriptRoot '使用说明.txt') $destination -Force
Set-Content (Join-Path $destination 'licenses\webview2-version.txt') '1.0.4370.26'
if ($Package -and -not $SkipZip) {
    $zip = Join-Path $OutputRoot ($name + '.zip')
    & (Join-Path $destination 'runtime\python.exe') (Join-Path $PSScriptRoot 'make_zip.py') $destination $zip
    if ($LASTEXITCODE -ne 0) { throw '压缩失败' }
    $hash = (Get-FileHash $zip -Algorithm SHA256).Hash
    Set-Content (Join-Path $OutputRoot ($name + '.sha256.txt')) "$hash  $name.zip"
}
Write-Host "完成：$destination"
