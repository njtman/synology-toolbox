// Read length-prefixed images on stdin. Never emit metadata or image bytes.
import Foundation
import ImageIO
import CoreGraphics

func checkImage(_ data: Data) -> String {
    guard let source = CGImageSourceCreateWithData(data as CFData, nil),
          CGImageSourceGetCount(source) > 0 else { return "unrecognized" }
    let options = [kCGImageSourceShouldCacheImmediately: true] as CFDictionary
    let type = (CGImageSourceGetType(source) as String?) ?? ""
    let count = type == "com.compuserve.gif" ? CGImageSourceGetCount(source) : 1
    for index in 0..<count {
        guard let image = CGImageSourceCreateImageAtIndex(source, index, options),
              image.width > 0, image.height > 0,
              let pixels = image.dataProvider?.data,
              CFDataGetLength(pixels) >= image.height * image.bytesPerRow
        else { return "decode_failed" }
        if CGImageSourceGetStatusAtIndex(source, index) != .statusComplete {
            return "incomplete"
        }
    }
    return CGImageSourceGetStatus(source) == .statusComplete ? "decoded" : "incomplete"
}

while let line = readLine(), let size = Int(line), size > 0 && size <= 268435456 {
    autoreleasepool {
        var bytes = Data(count: size)
        let n = bytes.withUnsafeMutableBytes { fread($0.baseAddress!, 1, size, stdin) }
        guard n == size else { exit(2) }
        print(checkImage(bytes))
        fflush(stdout)
    }
}
