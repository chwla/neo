# Reads the text in a picture, or in pages of a PDF, with Windows itself (Windows.Media.Ocr).
# ocr_windows.ps1 FILE [PAGE ...]   pages count from 0; prints one JSON line per page
param([Parameter(Mandatory)][string]$File, [Parameter(ValueFromRemainingArguments)][int[]]$Pages)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType = WindowsRuntime]
$null = [Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType = WindowsRuntime]

$tasks = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq "AsTask" -and $_.GetParameters().Count -eq 1 }
$withResult = ($tasks | Where-Object { $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
$without = ($tasks | Where-Object { $_.GetParameters()[0].ParameterType.Name -eq "IAsyncAction" })[0]
function Wait-Result($Operation, [type]$Type) {
    $task = $withResult.MakeGenericMethod($Type).Invoke($null, @($Operation))
    $null = $task.Wait(-1)
    $task.Result
}
function Wait-Done($Action) { $null = $without.Invoke($null, @($Action)).Wait(-1) }

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { [Console]::Error.WriteLine("no language"); exit 3 }

function Read-Stream($Stream) {
    $decoder = Wait-Result ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($Stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $largest = [Math]::Max($decoder.PixelWidth, $decoder.PixelHeight)
    $most = [Windows.Media.Ocr.OcrEngine]::MaxImageDimension
    $shape = New-Object Windows.Graphics.Imaging.BitmapTransform
    $scale = [Math]::Min(1, $most / $largest)
    $shape.ScaledWidth = [uint32][Math]::Floor($decoder.PixelWidth * $scale)
    $shape.ScaledHeight = [uint32][Math]::Floor($decoder.PixelHeight * $scale)
    $bitmap = Wait-Result ($decoder.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied, $shape, [Windows.Graphics.Imaging.ExifOrientationMode]::RespectExifOrientation, [Windows.Graphics.Imaging.ColorManagementMode]::DoNotColorManage)) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $found = Wait-Result ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $wide = $bitmap.PixelWidth; $high = $bitmap.PixelHeight
    $lines = foreach ($line in $found.Lines) {
        $boxes = @($line.Words | ForEach-Object { $_.BoundingRect })
        $left = ($boxes | Measure-Object -Property Left -Minimum).Minimum
        $top = ($boxes | Measure-Object -Property Top -Minimum).Minimum
        $right = ($boxes | Measure-Object -Property Right -Maximum).Maximum
        $bottom = ($boxes | Measure-Object -Property Bottom -Maximum).Maximum
        , @(($left / $wide), ($top / $high), (($right - $left) / $wide), (($bottom - $top) / $high), $line.Text)
    }
    [Console]::Out.WriteLine((ConvertTo-Json -Compress -Depth 4 -InputObject @($lines)))
    [Console]::Out.Flush()
}

$source = Wait-Result ([Windows.Storage.StorageFile]::GetFileFromPathAsync($File)) ([Windows.Storage.StorageFile])
if (-not $Pages) {
    $stream = Wait-Result ($source.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
    Read-Stream $stream
    exit 0
}
$document = Wait-Result ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($source)) ([Windows.Data.Pdf.PdfDocument])
foreach ($number in $Pages) {
    $page = $document.GetPage([uint32]$number)
    $options = New-Object Windows.Data.Pdf.PdfPageRenderOptions
    $scale = 2400 / [Math]::Max($page.Size.Width, $page.Size.Height)
    $options.DestinationWidth = [uint32]($page.Size.Width * $scale)
    $stream = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
    Wait-Done ($page.RenderToStreamAsync($stream, $options))
    Read-Stream $stream
    $page.Dispose()
}
