# Посредник между 64-битной программой и 32-битным COM-драйвером ККТ Посцентра (Addin.DrvFR).
# Запускается 32-битным PowerShell (SysWOW64). Логики кассы здесь нет: по каждой строке JSON из stdin
#   {"id": n, "set": {свойство: значение}, "call": "Метод" | null, "get": [свойства]}
# выставляет свойства, вызывает метод, читает свойства и пишет в stdout одну строку JSON
#   {"id": n, "rc": код метода | null, "result_code": ResultCode, "result_text": ResultCodeDescription,
#    "get": {свойство: значение}, "error": текст исключения | null}.
# {"quit": true} — разорвать связь с ККТ (если была) и выйти. При старте пишет {"ready": true|false, ...}.
param([string]$ProgId = "Addin.DrvFR")

[Console]::InputEncoding = [Text.Encoding]::UTF8
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$ErrorActionPreference = "Stop"
$T = [System.__ComObject]

function Send($obj) {
    [Console]::Out.WriteLine(($obj | ConvertTo-Json -Compress -Depth 4))
    [Console]::Out.Flush()
}

try {
    $drv = New-Object -ComObject $ProgId
} catch {
    Send @{ ready = $false; error = $_.Exception.Message }
    exit 1
}
$version = ""
try { $version = [string]$T.InvokeMember("DriverVersion", "GetProperty", $null, $drv, $null) } catch { }
Send @{ ready = $true; version = $version }

$connected = $false
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    if ($line.Trim() -eq "") { continue }
    $req = $line | ConvertFrom-Json
    if ($req.quit) {
        if ($connected) { try { [void]$T.InvokeMember("Disconnect", "InvokeMethod", $null, $drv, $null) } catch { } }
        break
    }
    $reply = @{ id = $req.id; rc = $null; result_code = 0; result_text = ""; get = @{}; error = $null }
    try {
        if ($req.set) {
            foreach ($p in $req.set.PSObject.Properties) {
                [void]$T.InvokeMember($p.Name, "SetProperty", $null, $drv, @($p.Value))
            }
        }
        if ($req.call) {
            $reply.rc = $T.InvokeMember($req.call, "InvokeMethod", $null, $drv, $null)
            $reply.result_code = [int]$T.InvokeMember("ResultCode", "GetProperty", $null, $drv, $null)
            $reply.result_text = [string]$T.InvokeMember("ResultCodeDescription", "GetProperty", $null, $drv, $null)
            if ($req.call -eq "Connect" -and $reply.result_code -eq 0) { $connected = $true }
            if ($req.call -eq "Disconnect") { $connected = $false }
        }
        foreach ($name in @($req.get)) {
            if ($name) { $reply.get[$name] = $T.InvokeMember($name, "GetProperty", $null, $drv, $null) }
        }
    } catch {
        $e = $_.Exception
        while ($e.InnerException) { $e = $e.InnerException }
        $reply.error = $e.Message
    }
    Send $reply
}
