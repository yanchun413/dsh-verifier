param([string]$DshHome="$HOME\.dsh",[string]$ProfileName="desktop",[switch]$Remove)
$ErrorActionPreference="Stop"
$root=$PSScriptRoot
$profileDir=Join-Path $DshHome "profiles\$ProfileName"
$manifest=Join-Path $profileDir 'package.json'
$pkg=Get-Content -LiteralPath $manifest -Raw -Encoding utf8 | ConvertFrom-Json
$name='dsh-verifier'
$link=Join-Path $profileDir 'node_modules\dsh-verifier'
$source=(Resolve-Path -LiteralPath $root).Path
if(Test-Path -LiteralPath $link){
  $item=Get-Item -LiteralPath $link
  if($item.LinkType -ne 'Junction' -or $item.Target -ne $source){throw 'Unexpected plugin path'}
}
if(!$Remove){
  Push-Location $root
  try{
    if(!(Test-Path .venv\Scripts\python.exe)){
      python -m venv .venv
      if($LASTEXITCODE){throw "venv"}
      .venv\Scripts\python -m pip install --no-cache-dir -r requirements.txt
      if($LASTEXITCODE){throw "pip"}
    }
    .venv\Scripts\python run.py init
    if($LASTEXITCODE){throw "init"}
  }finally{Pop-Location}
  if(!(Test-Path -LiteralPath $link)){
    [IO.Directory]::CreateDirectory((Split-Path $link)) | Out-Null
    New-Item -ItemType Junction -Path $link -Target $source | Out-Null
  }
  if($pkg.dsh.profile.bundles -contains $name){return}
  if(!$pkg.dependencies){$pkg | Add-Member -NotePropertyName dependencies -NotePropertyValue ([pscustomobject]@{}) -Force}
  $pkg.dependencies | Add-Member -NotePropertyName $name -NotePropertyValue ('link:'+$source.Replace('\','/')) -Force
  $pkg.dsh.profile.bundles+=@($name)
}else{
  if($pkg.dsh.profile.bundles -notcontains $name){return}
  $pkg.dependencies.PSObject.Properties.Remove($name)
  $pkg.dsh.profile.bundles=@($pkg.dsh.profile.bundles | Where-Object {$_ -ne $name})
}
Copy-Item -LiteralPath $manifest -Destination "$manifest.bak-verifier-$(Get-Date -Format yyyyMMddHHmmssfff)"
[IO.File]::WriteAllText("$manifest.verifier",($pkg | ConvertTo-Json -Depth 50),[Text.UTF8Encoding]::new($false))
[IO.File]::Replace("$manifest.verifier",$manifest,"$manifest.verifier.last")
if($Remove -and (Test-Path -LiteralPath $link)){[IO.Directory]::Delete($link)}
Write-Output "Updated $manifest"
