// macOS Vision OCR: prints one JSON object per recognized line, in pixel coordinates
// (top-left origin) of the input image.
//
//   swiftc -O vision_ocr.swift -o vision_ocr
//   ./vision_ocr screen.png [x y w h]      # optional crop rectangle in pixels
//
// Output: {"text": "...", "conf": 0.98, "x": 40, "y": 400, "w": 60, "h": 30}

import AppKit
import Foundation
import Vision

let args = CommandLine.arguments
guard args.count >= 2, let image = NSImage(contentsOfFile: args[1]),
      var cg = image.cgImage(forProposedRect: nil, context: nil, hints: nil)
else {
    FileHandle.standardError.write("usage: vision_ocr image.png [x y w h]\n".data(using: .utf8)!)
    exit(1)
}

var offX = 0, offY = 0
if args.count >= 6, let x = Int(args[2]), let y = Int(args[3]), let w = Int(args[4]), let h = Int(args[5]) {
    if let cropped = cg.cropping(to: CGRect(x: x, y: y, width: w, height: h)) {
        cg = cropped
        offX = x
        offY = y
    }
}
let width = Double(cg.width), height = Double(cg.height)

let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.usesLanguageCorrection = false
request.recognitionLanguages = ["en-US", "fr-FR", "tr-TR", "de-DE"]

do {
    try VNImageRequestHandler(cgImage: cg, options: [:]).perform([request])
} catch {
    FileHandle.standardError.write("ocr failed: \(error)\n".data(using: .utf8)!)
    exit(2)
}

for obs in request.results ?? [] {
    guard let best = obs.topCandidates(1).first else { continue }
    let b = obs.boundingBox  // normalized, bottom-left origin
    let row: [String: Any] = [
        "text": best.string,
        "conf": Double(best.confidence),
        "x": Int(b.minX * width) + offX,
        "y": Int((1 - b.maxY) * height) + offY,
        "w": Int(b.width * width),
        "h": Int(b.height * height),
    ]
    if let data = try? JSONSerialization.data(withJSONObject: row, options: [.sortedKeys]),
       let line = String(data: data, encoding: .utf8) {
        print(line)
    }
}
