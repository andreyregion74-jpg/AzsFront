# Тестовый посредник для test_combridge: первый запрос отвечается через 3 с (имитация зависшей команды драйвера),
# остальные — сразу; протокол тот же, что у azsfront/kassa/drvfr_bridge.ps1.
[Console]::InputEncoding = [Text.Encoding]::UTF8
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$first = $true
[Console]::Out.WriteLine('{"ready": true, "version": "slow"}')
[Console]::Out.Flush()
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $req = $line | ConvertFrom-Json
    if ($req.quit) { break }
    if ($first) { Start-Sleep -Seconds 3; $first = $false }
    $reply = @{ id = $req.id; rc = 0; result_code = 0; result_text = ""; get = @{}; error = $null }
    [Console]::Out.WriteLine(($reply | ConvertTo-Json -Compress))
    [Console]::Out.Flush()
}
