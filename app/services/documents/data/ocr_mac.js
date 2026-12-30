// Reads the text in a picture, or in pages of a PDF, with macOS itself (Vision).
// osascript -l JavaScript ocr_mac.js FILE [PAGE ...]   pages count from 0; prints one JSON line per page
ObjC.import("Vision");
ObjC.import("AppKit");
ObjC.import("Quartz");

function lines(handler) {
  const request = $.VNRecognizeTextRequest.alloc.init;
  request.recognitionLevel = 0; // accurate
  request.usesLanguageCorrection = true;
  if (request.respondsToSelector("setAutomaticallyDetectsLanguage:")) request.automaticallyDetectsLanguage = true;
  if (!handler.performRequestsError($([request]), null)) return null;
  return request.results.js.map((found) => {
    const box = found.boundingBox;
    return [box.origin.x, 1 - box.origin.y - box.size.height, box.size.width, box.size.height, found.topCandidates(1).js[0].string.js];
  });
}

function say(result) {
  const text = $.NSString.alloc.initWithUTF8String(JSON.stringify(result) + "\n");
  $.NSFileHandle.fileHandleWithStandardOutput.writeData(text.dataUsingEncoding($.NSUTF8StringEncoding));
}

function run(argv) {
  const file = $.NSURL.fileURLWithPath(argv[0]);
  if (argv.length === 1) {
    say(lines($.VNImageRequestHandler.alloc.initWithURLOptions(file, $({}))));
    return;
  }
  const document = $.PDFDocument.alloc.initWithURL(file);
  for (const number of argv.slice(1)) {
    const page = document.pageAtIndex(Number(number));
    const size = page.boundsForBox(0).size;
    const scale = 2400 / Math.max(size.width, size.height);
    const picture = page.thumbnailOfSizeForBox($.NSMakeSize(size.width * scale, size.height * scale), 0);
    say(lines($.VNImageRequestHandler.alloc.initWithCGImageOptions(picture.CGImageForProposedRectContextHints(null, $(), $()), $({}))));
  }
}
