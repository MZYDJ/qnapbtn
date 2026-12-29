# 打包 .fpk：fnpack build + 修正 tar 权限位
#   .\tools\build.ps1            未签名包（本地自用）
#   .\tools\build.ps1 -Sign      用已导入的开发者证书签名（上架用，需先 fnpack cert import）
param(
    [switch]$Sign,
    [string]$Fnpack = "fnpack"
)

$ErrorActionPreference = 'Stop'
$proj = Split-Path -Parent $PSScriptRoot
Push-Location $proj
try {
    $appname = (Select-String -Path manifest -Pattern '^appname=(.+)$').Matches[0].Groups[1].Value.Trim()
    $version = (Select-String -Path manifest -Pattern '^version=(.+)$').Matches[0].Groups[1].Value.Trim()
    $raw = "$appname.fpk"
    $out = "${appname}_${version}_x86.fpk"

    $buildArgs = @('build')
    if (-not $Sign) { $buildArgs += '--nosign' }
    & $Fnpack @buildArgs
    if ($LASTEXITCODE -ne 0) { throw "fnpack build 失败（退出码 $LASTEXITCODE）" }

    # Windows 版 fnpack 打出的 cmd/* 权限是 0666，必须重写 tar 头，否则 fnOS 里脚本不可执行。
    # 签名包只能改外层：重压 app.tgz 会改变它的内容哈希，META-INF/checksums.json 立即失效，
    # 所以 -Sign 时传 -SkipAppTgz；包内 .py/.sh 一律用解释器调用，不依赖可执行位。
    $patchArgs = @{ InFpk = $raw; OutFpk = $out }
    if ($Sign) { $patchArgs['SkipAppTgz'] = $true }
    & (Join-Path $PSScriptRoot 'fix-fpk-mode.ps1') @patchArgs

    tar -tvf $out | Select-String '^[-d].*cmd/|app\.tgz'
    Write-Output "`n产物：$proj\$out"
}
finally {
    Pop-Location
}
