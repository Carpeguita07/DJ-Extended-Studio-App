# Pasa todas las pruebas de análisis en paralelo. Uso: todo.ps1 [semillas] [carpetas de canciones]
param([int[]]$Seeds = @(11, 22), [string[]]$Songs = @())
$root = Split-Path $PSScriptRoot
$run = { param($root, $list) Set-Location $root; $env:PYTHONIOENCODING = 'utf-8'; [Console]::OutputEncoding = [Text.Encoding]::UTF8
    & .\.venv\Scripts\python.exe -W ignore @list; "exit $LASTEXITCODE ($list)" }
$jobs = @()
$all = @(, @('tests\test_styles.py')) + @(, @('tests\test_grid.py')) + @(, @('tests\test_extend.py'))
foreach ($s in $Seeds) { $all += , @('tests\test_styles.py', '--azar', '12', "$s") }
if ($Songs.Count) { $all += , (@('tests\check_songs.py') + $Songs) }
# de tres en tres, para no saturar la memoria de la GPU
for ($i = 0; $i -lt $all.Count; $i += 3) {
    $jobs = foreach ($a in $all[$i..([Math]::Min($i + 2, $all.Count - 1))]) { Start-Job $run -ArgumentList $root, $a }
    $jobs | Wait-Job | Receive-Job
}
