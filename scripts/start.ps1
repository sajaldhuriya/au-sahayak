param([switch]$NoBrowser)
& (Join-Path $PSScriptRoot "../local_tools/start.ps1") -Profile Studio -NoBrowser:$NoBrowser
