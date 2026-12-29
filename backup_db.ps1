#!/usr/bin/env pwsh
# Ologunebi Signature Kitchen - Database Backup Script (Windows PowerShell)
# Usage: .\backup_db.ps1
# Schedule with Task Scheduler for daily/weekly backups

$ErrorActionPreference = "Stop"

# Configuration
$dbName = "ologunebi_signature_kitchen"
$dbUser = "root"
$dbHost = "localhost"
$dbPort = "3306"
# Read password from environment variable
$dbPassword = $env:DB_PASSWORD

$backupDir = "C:\Backups\ologunebi"
$dateStamp = Get-Date -Format "yyyyMMdd_HHmmss"
$backupFile = "$backupDir\$dbName`_$dateStamp.sql"
$zipFile = "$backupDir\$dbName`_$dateStamp.sql.gz"
$retentionDays = 7

# Create backup directory if it doesn't exist
if (-not (Test-Path $backupDir)) {
    New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
}

# Dump database using mysqldump
$mysqldump = "C:\Program Files\MySQL\MySQL Server 8.0\bin\mysqldump.exe"
if (-not (Test-Path $mysqldump)) {
    # Try common alternative paths
    $possiblePaths = @(
        "C:\Program Files\MySQL\MySQL Server 8.0\bin\mysqldump.exe",
        "C:\Program Files\MySQL\MySQL Server 5.7\bin\mysqldump.exe",
        "C:\xampp\mysql\bin\mysqldump.exe"
    )
    $mysqldump = $possiblePaths | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $mysqldump) {
        Write-Error "mysqldump not found. Please install MySQL client tools or update the path."
    }
}

# Build mysqldump command
$dumpArgs = @(
    "-h", $dbHost,
    "-P", $dbPort,
    "-u", $dbUser,
    "--single-transaction",
    "--routines",
    "--triggers",
    "--events",
    $dbName
)

if ($dbPassword) {
    $dumpArgs += "--password=$dbPassword"
}

Write-Host "Starting database backup: $backupFile" -ForegroundColor Green
& $mysqldump @dumpArgs > $backupFile

if ($LASTEXITCODE -ne 0) {
    Write-Error "mysqldump failed with exit code $LASTEXITCODE"
}

# Compress the backup
Compress-Archive -Path $backupFile -DestinationPath $zipFile -Force
Remove-Item $backupFile

Write-Host "Backup completed: $zipFile" -ForegroundColor Green

# Clean up old backups (older than retention days)
$cutoffDate = (Get-Date).AddDays(-$retentionDays)
Get-ChildItem -Path $backupDir -Filter "*.sql.gz" | Where-Object { $_.CreationTime -lt $cutoffDate } | Remove-Item -Force

Write-Host "Backup cleanup completed." -ForegroundColor Green
