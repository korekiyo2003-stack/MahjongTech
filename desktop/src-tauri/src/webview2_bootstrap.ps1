# Embedded by webview2_preflight.rs, not a sidecar required for the customer.
[CmdletBinding()]
param([ValidateSet('Check','Install','Test','Inspect')][string]$Mode='Check')
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$guid='{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
$client='SOFTWARE\Microsoft\EdgeUpdate\Clients\'+$guid
$policy='SOFTWARE\Policies\Microsoft\EdgeUpdate'
$rootPin='847DF6A78497943F27FC72EB93F9A637320A02B561D0A91B09E87A7807ED7C61'
$initial=[Uri]'https://go.microsoft.com/fwlink/p/?LinkId=2124703'
$exeName='MicrosoftEdgeWebview2Setup.exe'

function Is-RuntimeVersion([string]$Value){
    if($Value -cnotmatch '\A[0-9]{1,9}(?:\.[0-9]{1,9}){3}\z'){return $false}
    return [version]$Value -gt [version]'0.0.0.0'
}
function Has-Reg([Microsoft.Win32.RegistryHive]$Hive,[Microsoft.Win32.RegistryView]$View,[string]$Path,[switch]$Runtime){
    $base=[Microsoft.Win32.RegistryKey]::OpenBaseKey($Hive,$View)
    try{
        $entry=$base.OpenSubKey($Path,$false)
        if(!$entry){return $false}
        try{
            if(!$Runtime){return $true}
            if('pv' -notin $entry.GetValueNames() -or $entry.GetValueKind('pv') -ne [Microsoft.Win32.RegistryValueKind]::String){return $false}
            return (Is-RuntimeVersion ([string]$entry.GetValue('pv')))
        }finally{$entry.Dispose()}
    }finally{$base.Dispose()}
}
function Is-RuntimePresent{
    $machine=Has-Reg LocalMachine Registry32 $client -Runtime
    $user=Has-Reg CurrentUser Default $client -Runtime
    return ($machine -or $user)
}
function Eligibility([bool]$Present,[bool]$Elevated,[bool]$Managed,[bool]$MachineUpdater){
    if($Present){return 0}
    # 有系统级更新器或管理员身份时也照常装：微软的安装器会自己选整机安装，需要时由它弹出许可
    if($Managed){return 13}
    return 10
}
function Current-State{
    if(Is-RuntimePresent){return 0}
    $win=[Security.Principal.WindowsIdentity]::GetCurrent()
    try{$elevated=[Security.Principal.WindowsPrincipal]::new($win).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) -or
        $win.IsSystem -or $win.IsAnonymous -or $win.IsGuest -or !$win.IsAuthenticated}
    finally{$win.Dispose()}
    $managed=(Has-Reg LocalMachine Registry32 $policy) -or (Has-Reg LocalMachine Registry64 $policy) -or (Has-Reg CurrentUser Default $policy)
    $machine=(Has-Reg LocalMachine Registry32 'SOFTWARE\Microsoft\EdgeUpdate') -or
      (Has-Reg LocalMachine Registry64 'SOFTWARE\Microsoft\EdgeUpdate') -or
      (Has-Reg LocalMachine Default 'SYSTEM\CurrentControlSet\Services\edgeupdate') -or
      (Has-Reg LocalMachine Default 'SYSTEM\CurrentControlSet\Services\edgeupdatem') -or
      (Has-Reg LocalMachine Default 'SYSTEM\CurrentControlSet\Services\MicrosoftEdgeUpdateService')
    foreach($kind in 'ProgramFilesX86','ProgramFiles'){
        $base=[Environment]::GetFolderPath([Environment+SpecialFolder]$kind)
        if($base -and [IO.Directory]::Exists((Join-Path $base 'Microsoft\EdgeUpdate'))){$machine=$true}
    }
    return (Eligibility $false $elevated $managed $machine)
}
function Redirect-OK([Uri]$Url){
    if(!$Url.IsAbsoluteUri -or $Url.Scheme -cne 'https' -or $Url.Port -ne 443 -or $Url.UserInfo -or $Url.Fragment){return $false}
    if($Url.AbsoluteUri -ceq $initial.AbsoluteUri){return $true}
    return ($Url.IdnHost -cin @('msedge.sf.dl.delivery.mp.microsoft.com','msedge.sb.dl.delivery.mp.microsoft.com','download.microsoft.com') -and
      $Url.AbsolutePath -cmatch '/MicrosoftEdgeWebview2Setup\.exe\z' -and !$Url.Query)
}
function Download-VerifiedOrigin([IO.FileStream]$Out,[bool]$Direct){
    [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12
    $limit=8*1024*1024
    $uri=$initial
    $until=[DateTime]::UtcNow.AddSeconds(48)
    for($i=0;$i -lt 5;$i++){
        if(!(Redirect-OK $uri) -or [DateTime]::UtcNow -gt $until){throw 'E-WV-TLS'}
        $req=[Net.HttpWebRequest]::CreateHttp($uri)
        $req.AllowAutoRedirect=$false
        if($Direct){$req.Proxy=$null}
        $req.UseDefaultCredentials=$false
        $req.Credentials=$null
        $req.Timeout=10000
        $req.ReadWriteTimeout=10000
        $req.Method='GET'
        $res=[Net.HttpWebResponse]$req.GetResponse()
        try{
            $http=[int]$res.StatusCode
            if($http -in 301,302,303,307,308){
                $loc=$res.Headers['Location']
                if(!$loc){throw 'E-WV-TLS'}
                $uri=[Uri]::new($uri,$loc)
                continue
            }
            if($http -ne 200 -or $uri.IdnHost -ceq 'go.microsoft.com' -or $res.ContentLength -gt $limit -or
                ($res.ContentLength -ge 0 -and $res.ContentLength -lt 32768)){throw 'E-WV-SIZE'}
            $stream=$res.GetResponseStream()
            try{
                $b=New-Object byte[] 32768
                $n=0
                while(($got=$stream.Read($b,0,$b.Length)) -gt 0){
                    $n+=$got
                    if($n -gt $limit -or [DateTime]::UtcNow -gt $until){throw 'E-WV-SIZE'}
                    $Out.Write($b,0,$got)
                }
                if($n -lt 32768 -or ($res.ContentLength -ge 0 -and $n -ne $res.ContentLength)){throw 'E-WV-SIZE'}
            }finally{$stream.Dispose()}
            $Out.Flush($true)
            $Out.Position=0
            if($Out.ReadByte() -ne 77 -or $Out.ReadByte() -ne 90){throw 'E-WV-PE'}
            return
        }finally{$res.Dispose()}
    }
    throw 'E-WV-REDIRECT'
}
function Is-OfficialSignature([bool]$Valid,[string]$Name,[string]$RootHash){
    return ($Valid -and $Name -ceq 'Microsoft Corporation' -and $RootHash -ceq $rootPin)
}
function Verify-Executable([string]$Path){
    $sig=Get-AuthenticodeSignature -LiteralPath $Path
    if($sig.Status -ne 'Valid' -or !$sig.SignerCertificate){return $false}
    $name=$sig.SignerCertificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName,$false)
    $chain=[Security.Cryptography.X509Certificates.X509Chain]::new()
    $hash=[Security.Cryptography.SHA256]::Create()
    try{
        $chain.ChainPolicy.RevocationMode=[Security.Cryptography.X509Certificates.X509RevocationMode]::Online
        $chain.ChainPolicy.RevocationFlag=[Security.Cryptography.X509Certificates.X509RevocationFlag]::ExcludeRoot
        # 查不到吊销状态（断网、代理失效、地区网络限制）不算失败，确认被吊销才拒绝
        $chain.ChainPolicy.VerificationFlags=[Security.Cryptography.X509Certificates.X509VerificationFlags]'IgnoreEndRevocationUnknown,IgnoreCertificateAuthorityRevocationUnknown'
        $chain.ChainPolicy.UrlRetrievalTimeout=[TimeSpan]::FromSeconds(8)
        $null=$chain.ChainPolicy.ApplicationPolicy.Add([Security.Cryptography.Oid]::new('1.3.6.1.5.5.7.3.3'))
        if(!$chain.Build($sig.SignerCertificate)){
            # Windows 已经判定签名有效。这里只是取不到中间证书或吊销状态时，以它的结果为准
            $odd=@($chain.ChainStatus|Where-Object{$_.Status.ToString() -notin 'PartialChain','RevocationStatusUnknown','OfflineRevocation'})
            return ($odd.Count -eq 0 -and $name -ceq 'Microsoft Corporation')
        }
        if($chain.ChainElements.Count -lt 2){return $false}
        $digest=[BitConverter]::ToString($hash.ComputeHash($chain.ChainElements[$chain.ChainElements.Count-1].Certificate.RawData)).Replace('-','')
        return (Is-OfficialSignature $true $name $digest)
    }finally{$hash.Dispose();$chain.Dispose()}
}
function Safe-Base{
    $path=[Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
    if(!$path -or [IO.DriveInfo]::new([IO.Path]::GetPathRoot($path)).DriveType -ne 'Fixed'){throw 'E-WV-LOCAL'}
    for($item=[IO.DirectoryInfo]::new($path);$item;$item=$item.Parent){
        if(!$item.Exists -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'E-WV-LOCAL'}
    }
    return $path
}
function New-PrivateDirectory{
    $parent=Safe-Base
    $dir=Join-Path $parent ('MahjongTech-WebView2-'+[Guid]::NewGuid().ToString('N'))
    $who=[Security.Principal.WindowsIdentity]::GetCurrent()
    try{
        $sid=$who.User
        $acl=[Security.AccessControl.DirectorySecurity]::new()
        $acl.SetOwner($sid)
        $acl.SetAccessRuleProtection($true,$false)
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
        if([IO.Directory]::Exists($dir)){throw 'E-WV-LOCAL'}
        # Supported on the Windows PowerShell/.NET Framework host. Also work with a modern test host.
        if($PSVersionTable.PSEdition -eq 'Desktop'){[void][IO.Directory]::CreateDirectory($dir,$acl)}
        else{[IO.FileSystemAclExtensions]::Create([IO.DirectoryInfo]::new($dir),$acl)}
        $d=Get-Acl -LiteralPath $dir
        $rules=@($d.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]))
        if(!$d.AreAccessRulesProtected -or $d.GetOwner([Security.Principal.SecurityIdentifier]).Value -cne $sid.Value -or
            $rules.Count -ne 1 -or $rules[0].IdentityReference.Value -cne $sid.Value){throw 'E-WV-LOCAL'}
        return $dir
    }finally{$who.Dispose()}
}
function Invoke-Bootstrap([bool]$Inspect){
    if(!$Inspect){
        $state=Current-State
        if($state -ne 10){return $state}
    }
    # Bind the Authenticode and ACL cmdlets to the inbox security module, not a
    # caller-provided module path. No PowerShell execution policy is changed.
    $securityModule=[IO.Path]::Combine($PSHOME,'Modules','Microsoft.PowerShell.Security','Microsoft.PowerShell.Security.psd1')
    Import-Module -Name $securityModule -ErrorAction Stop
    $temp=New-PrivateDirectory
    $exe=Join-Path $temp $exeName
    $download=$null
    $locked=$null
    $process=$null
    $keep=$false
    try{
        try{
            $download=[IO.FileStream]::new($exe,[IO.FileMode]::CreateNew,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
            # 先跟随系统代理，失败再直连
            try{Download-VerifiedOrigin $download $false}catch{$download.SetLength(0);Download-VerifiedOrigin $download $true}
        }catch{return 30}
        finally{if($download){$download.Dispose()}}
        # Hold a share-read-only handle for trust verification and process launch.
        $locked=[IO.FileStream]::new($exe,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read)
        if(!(Verify-Executable $exe)){return 31}
        if($Inspect){
            [Console]::WriteLine(('OFFICIAL_SIGNED_ONLY {0}' -f (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash))
            return 0
        }
        $state=Current-State
        if($state -ne 10){return $state}
        $start=[Diagnostics.ProcessStartInfo]::new()
        $start.FileName=$exe
        $start.WorkingDirectory=$temp
        $start.Arguments='/install'
        $start.UseShellExecute=$false
        $start.CreateNoWindow=$true
        try{$process=[Diagnostics.Process]::Start($start)}catch{return 32}
        if(!$process.WaitForExit(1200000)){$keep=$true;return 35}
        if($process.ExitCode -ne 0){return 37}
        for($i=0;$i -lt 10;$i++){
            if(Is-RuntimePresent){return 36}
            [Threading.Thread]::Sleep(500)
        }
        return 33
    }finally{
        if($process){$process.Dispose()}
        if($locked){$locked.Dispose()}
        if(!$keep){
            if([IO.File]::Exists($exe)){[IO.File]::Delete($exe)}
            if([IO.Directory]::GetFileSystemEntries($temp).Count -eq 0){[IO.Directory]::Delete($temp,$false)}
        }
    }
}
function Test-Synthetic{
    $expected=@(
        ((Eligibility $true $true $true $true) -eq 0),
        ((Eligibility $false $false $false $false) -eq 10),
        ((Eligibility $false $true $false $false) -eq 10),
        ((Eligibility $false $false $true $false) -eq 13),
        ((Eligibility $false $false $false $true) -eq 10),
        (Is-RuntimeVersion '158.0.4370.61'),
        (!(Is-RuntimeVersion '0.0.0.0')),
        (!(Is-RuntimeVersion '@MS Edge current')),
        (!(Is-RuntimeVersion '1.0.0')),
        (Redirect-OK $initial),
        (Redirect-OK ([Uri]'https://msedge.sf.dl.delivery.mp.microsoft.com/filestreamingservice/files/microsoft/MicrosoftEdgeWebview2Setup.exe')),
        (!(Redirect-OK ([Uri]'http://go.microsoft.com/fwlink/p/?LinkId=2124703'))),
        (!(Redirect-OK ([Uri]'https://go.microsoft.com@example.net/MicrosoftEdgeWebview2Setup.exe'))),
        (!(Redirect-OK ([Uri]'https://msedge.sf.dl.delivery.mp.microsoft.com.example.net/MicrosoftEdgeWebview2Setup.exe'))),
        (!(Redirect-OK ([Uri]'https://msedge.sf.dl.delivery.mp.microsoft.com:444/MicrosoftEdgeWebview2Setup.exe'))),
        (!(Redirect-OK ([Uri]'https://download.microsoft.com/Unexpected.exe'))),
        (Is-OfficialSignature $true 'Microsoft Corporation' $rootPin),
        (!(Is-OfficialSignature $false 'Microsoft Corporation' $rootPin)),
        (!(Is-OfficialSignature $true 'Microsoft Corporation' ('0'*64))),
        (!(Is-OfficialSignature $true 'Other Publisher' $rootPin))
    )
    if(@($expected|Where-Object{!$_}).Count){exit 1}
    [Console]::WriteLine(('SYNTHETIC_PASS {0}' -f $expected.Count))
    exit 0
}
try{
    switch($Mode){
        'Test' { Test-Synthetic }
        'Check' { exit (Current-State) }
        'Install' { exit (Invoke-Bootstrap $false) }
        'Inspect' { exit (Invoke-Bootstrap $true) }
    }
}catch{exit 34}
