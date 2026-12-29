param(
    [Parameter(Mandatory = $true)][string]$InFpk,
    [Parameter(Mandatory = $true)][string]$OutFpk,
    # 签名包必须用这个开关：只改外层 cmd/* 的权限位，绝不重压 app.tgz
    # （重压会改变 app.tgz 的内容哈希，META-INF/checksums.json 立刻失效）
    [switch]$SkipAppTgz
)

$ErrorActionPreference = 'Stop'

# .NET 的 File API 用的是进程级 [Environment]::CurrentDirectory，PowerShell 的
# Push-Location/Set-Location 不会同步它，相对路径会落到调用者的初始目录。
# 这里统一按当前 PowerShell 位置补成绝对路径，避免打包时找不到输入文件。
function Resolve-Relative([string]$p) {
    if ([System.IO.Path]::IsPathRooted($p)) { return $p }
    return [System.IO.Path]::Combine((Get-Location).ProviderPath, $p)
}
$InFpk = Resolve-Relative $InFpk
$OutFpk = Resolve-Relative $OutFpk

function Get-TarEntries {
    param([byte[]]$Data)
    $list = [System.Collections.Generic.List[object]]::new()
    $pos = 0
    while ($pos + 512 -le $Data.Length) {
        $hdr = New-Object byte[] 512
        [Array]::Copy($Data, $pos, $hdr, 0, 512)
        $allZero = $true
        foreach ($b in $hdr) { if ($b -ne 0) { $allZero = $false; break } }
        if ($allZero) { break }

        $name = [System.Text.Encoding]::UTF8.GetString($hdr, 0, 100).Split([char]0)[0]
        $modeStr = [System.Text.Encoding]::ASCII.GetString($hdr, 100, 8).Split([char]0)[0].Trim()
        $sizeStr = [System.Text.Encoding]::ASCII.GetString($hdr, 124, 12).Split([char]0)[0].Trim()
        $mtimeStr = [System.Text.Encoding]::ASCII.GetString($hdr, 136, 12).Split([char]0)[0].Trim()
        $type = [char]$hdr[156]

        $size = 0
        if ($sizeStr) { $size = [Convert]::ToInt64($sizeStr, 8) }
        $mtime = 0
        if ($mtimeStr) { $mtime = [Convert]::ToInt64($mtimeStr, 8) }

        $content = New-Object byte[] $size
        if ($size -gt 0) { [Array]::Copy($Data, $pos + 512, $content, 0, $size) }

        [void]$list.Add([pscustomobject]@{
                Name    = $name
                Mode    = $(if ($modeStr) { [Convert]::ToInt32($modeStr, 8) } else { 644 })
                Mtime   = $mtime
                Type    = $type
                Content = $content
            })
        $pos += 512 + ([math]::Ceiling($size / 512) * 512)
    }
    return $list.ToArray()
}

function Set-Octal([byte[]]$Hdr, [int]$Offset, [int]$Length, [int]$Value) {
    $oct = [Convert]::ToString($Value, 8).PadLeft($Length - 1, '0')
    $bytes = [System.Text.Encoding]::ASCII.GetBytes($oct)
    [Array]::Copy($bytes, 0, $Hdr, $Offset, $bytes.Length)
    $Hdr[$Offset + $Length - 1] = 0
}

function Write-TarBytes {
    param([object[]]$Entries)
    $ms = [System.IO.MemoryStream]::new()
    foreach ($e in $Entries) {
        $hdr = New-Object byte[] 512
        $nameBytes = [System.Text.Encoding]::UTF8.GetBytes($e.Name)
        $n = [math]::Min(100, $nameBytes.Length)
        [Array]::Copy($nameBytes, 0, $hdr, 0, $n)

        Set-Octal $hdr 100 8 $e.Mode
        Set-Octal $hdr 108 8 0
        Set-Octal $hdr 116 8 0
        Set-Octal $hdr 124 12 $e.Content.Length
        $mtime = if ($e.Mtime -gt 0) { $e.Mtime } else { [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() }
        Set-Octal $hdr 136 12 $mtime
        $hdr[156] = [byte][char]$e.Type

        for ($i = 148; $i -lt 156; $i++) { $hdr[$i] = 0x20 }
        $sum = 0
        foreach ($b in $hdr) { $sum += $b }
        $chk = [Convert]::ToString($sum, 8).PadLeft(6, '0')
        $chkBytes = [System.Text.Encoding]::ASCII.GetBytes($chk)
        [Array]::Copy($chkBytes, 0, $hdr, 148, 6)
        $hdr[154] = 0
        $hdr[155] = 0x20

        $ms.Write($hdr, 0, 512)
        if ($e.Content.Length -gt 0) { $ms.Write($e.Content, 0, $e.Content.Length) }
        $pad = ([math]::Ceiling($e.Content.Length / 512) * 512) - $e.Content.Length
        if ($pad -gt 0) { $ms.Write((New-Object byte[] $pad), 0, $pad) }
    }
    $ms.Write((New-Object byte[] 1024), 0, 1024)
    return $ms.ToArray()
}

function Expand-Gzip {
    param([byte[]]$Data)
    $in = [System.IO.MemoryStream]::new($Data)
    $gz = [System.IO.Compression.GZipStream]::new($in, [System.IO.Compression.CompressionMode]::Decompress)
    $out = [System.IO.MemoryStream]::new()
    $gz.CopyTo($out)
    $gz.Dispose()
    return $out.ToArray()
}

function Compress-Gzip {
    param([byte[]]$Data)
    $out = [System.IO.MemoryStream]::new()
    $gz = [System.IO.Compression.GZipStream]::new($out, [System.IO.Compression.CompressionLevel]::Optimal, $true)
    $gz.Write($Data, 0, $Data.Length)
    $gz.Dispose()
    return $out.ToArray()
}

$raw = [System.IO.File]::ReadAllBytes($InFpk)
$tar = Expand-Gzip $raw
$entries = Get-TarEntries $tar

foreach ($e in $entries) {
    if ($e.Type -eq '5') {
        $e.Mode = 493  # 0755
        continue
    }
    if ($e.Name -eq 'app.tgz' -and -not $SkipAppTgz) {
        $inner = Expand-Gzip $e.Content
        $innerEntries = Get-TarEntries $inner
        foreach ($ie in $innerEntries) {
            if ($ie.Type -eq '5') { $ie.Mode = 493; continue }
            if ($ie.Name -match '\.(sh|py)$') { $ie.Mode = 493 } else { $ie.Mode = 420 }
        }
        $e.Content = Compress-Gzip (Write-TarBytes $innerEntries)
        continue
    }
    if ($e.Name -like 'cmd/*') { $e.Mode = 493 } else { $e.Mode = 420 }
}

$newTar = Write-TarBytes $entries
[System.IO.File]::WriteAllBytes($OutFpk, (Compress-Gzip $newTar))
Write-Output ("written: {0} ({1} bytes)" -f $OutFpk, (Get-Item $OutFpk).Length)
