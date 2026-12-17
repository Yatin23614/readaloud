<#
.SYNOPSIS
  Stops ReadAloud and removes its shortcuts. Delete the folder afterwards to remove it completely.
#>
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

# Ask the running service to quit (it listens on localhost only).
try {
    $client = New-Object System.Net.Sockets.TcpClient('127.0.0.1', 47891)
    $stream = $client.GetStream()
    $bytes = [Text.Encoding]::UTF8.GetBytes('{"cmd": "quit"}')
    $stream.Write($bytes, 0, $bytes.Length)
    $client.Client.Shutdown([System.Net.Sockets.SocketShutdown]::Send)
    Start-Sleep -Milliseconds 500
    $client.Close()
    Write-Host 'Stopped ReadAloud.'
} catch {
    Write-Host 'ReadAloud was not running.'
}

$links = @(
    (Join-Path ([Environment]::GetFolderPath('Programs')) 'ReadAloud.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Programs')) 'ReadAloud Settings.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Startup')) 'ReadAloud.lnk')
)
foreach ($l in $links) {
    if (Test-Path $l) { Remove-Item $l; Write-Host "Removed $l" }
}
Write-Host "Done. You can now delete $here"
