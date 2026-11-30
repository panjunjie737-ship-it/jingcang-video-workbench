param([Parameter(Mandatory=$true)][string]$Request)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.SoftwareBitmap,Windows.Foundation,ContentType=WindowsRuntime]
$asTask=([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1)
function Await($Operation,[Type]$ResultType) { $t=$asTask.MakeGenericMethod($ResultType).Invoke($null,@($Operation)); $t.Wait(); return $t.Result }
$run=Split-Path -Parent $Request
$task=Get-Content -LiteralPath $Request -Raw -Encoding UTF8 | ConvertFrom-Json
$engine=[Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { throw 'No installed OCR language' }
$frames=@()
foreach ($image in $task.images) {
  $stream=$null;$bitmap=$null
  $frame=@{key=$image.key;name=$image.name;time=$image.time;lines=@()}
  try {
    $file=Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($image.path)) ([Windows.Storage.StorageFile])
    $stream=Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder=Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap=Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $result=Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    foreach ($line in $result.Lines) {
      $left=[double]::PositiveInfinity;$top=[double]::PositiveInfinity;$right=0.0;$bottom=0.0
      foreach ($word in $line.Words) {
        $b=$word.BoundingRect
        $left=[Math]::Min($left,$b.X);$top=[Math]::Min($top,$b.Y)
        $right=[Math]::Max($right,$b.X+$b.Width);$bottom=[Math]::Max($bottom,$b.Y+$b.Height)
      }
      if ($line.Words.Count -gt 0) {
        $frame.lines+=@{text=$line.Text;box=@{x=$left/$bitmap.PixelWidth;y=$top/$bitmap.PixelHeight;width=($right-$left)/$bitmap.PixelWidth;height=($bottom-$top)/$bitmap.PixelHeight}}
      }
    }
  } catch { $frame.error='本帧识别失败，不能视为无文字' }
  finally { if ($null -ne $bitmap) {$bitmap.Dispose()};if ($null -ne $stream) {$stream.Dispose()} }
  $frames+= $frame
  $statusPath=Join-Path (Split-Path -Parent $run) 'status.json'
  $progress=Get-Content -LiteralPath $statusPath -Raw -Encoding UTF8 | ConvertFrom-Json
  if ($progress.status -ne 'running' -or $progress.run_id -ne (Split-Path -Leaf $run)) { throw 'Task superseded' }
  $progress.done=$frames.Count
  $tempStatus=Join-Path $run 'progress.tmp'
  [IO.File]::WriteAllText($tempStatus,($progress | ConvertTo-Json -Compress),[Text.UTF8Encoding]::new($false))
  [IO.File]::Replace($tempStatus,$statusPath,[NullString]::Value)
}
$output=@{languages=@([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object {$_.LanguageTag});recognizer_language=$engine.RecognizerLanguage.LanguageTag;frames=@($frames)}
$output | ConvertTo-Json -Depth 12 -Compress | Set-Content -LiteralPath (Join-Path $run 'ocr-result.json') -Encoding UTF8
