// Level one frame of Tacopai's USB camera on the Mac. No motor or camera control.
import Foundation
import CoreGraphics
import ImageIO
import UniformTypeIdentifiers

func stop(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}
let args = CommandLine.arguments
guard args.count >= 2, let input = CGImageSourceCreateWithURL(URL(fileURLWithPath: args[1]) as CFURL, nil),
      let frame = CGImageSourceCreateImageAtIndex(input, 0, nil) else { stop("画像を読み込めません") }
let w = frame.width, h = frame.height
let a = 960, b = 540
guard w == 1920 && h == 1080 else { stop("フルHDで撮影してください") }
guard let gray = CGContext(data:nil, width:a, height:b, bitsPerComponent:8, bytesPerRow:a,
                            space:CGColorSpaceCreateDeviceGray(), bitmapInfo:0) else { stop("濃淡を取得できません") }
gray.interpolationQuality = .high
gray.draw(frame, in: CGRect(x:0,y:0,width:a,height:b))
let pixels = gray.data!.assumingMemoryBound(to: UInt8.self)
struct Edge { let x, y: Double }
var vertical = [Edge](), horizontal = [Edge]()
// Use long lines, not the colour or the brightness of the room.
for y in 4..<(b-4) {
    for x in 4..<(a-4) {
        let i = y*a+x
        let dx = abs(Int(pixels[i+1])-Int(pixels[i-1]))
        let dy = abs(Int(pixels[i+a])-Int(pixels[i-a]))
        if dx>32 && dx>2*dy { vertical.append(Edge(x:Double(x),y:Double(y))) }
        if dy>32 && dy>2*dx { horizontal.append(Edge(x:Double(y),y:Double(-x))) }
    }
}
// The most parallel edges project to the tallest peaks. Interpolate votes to
// suppress aliasing at whole-pixel boundaries.
func estimate(_ edges:[Edge]) -> (angle:Double, score:Double) {
    if edges.count<90 { return (0,0) }
    var scores = [Double]()
    for n in -175...175 {
        let t=Double(n)*Double.pi/1800, c=cos(t), s=sin(t)
        var bins = [Double](repeating:0,count:1600)
        for p in edges {
            let d=360+c*p.x+s*p.y
            let i=Int(d), frac=d-Double(i)
            bins[i] += 1-frac
            bins[i+1] += frac
        }
        var sum=0.0
        for i in 1..<(bins.count-1) {
            let v=(bins[i-1]+2*bins[i]+bins[i+1])*0.25
            sum += v*v
        }
        scores.append(sum)
    }
    let k = scores.indices.max(by:{ scores[$0]<scores[$1] })!
    return (Double(k-175)/10, scores[k]/max(1,scores.sorted()[175]))
}
let v=estimate(vertical), hLine=estimate(horizontal)
let both = abs(v.angle-hLine.angle)<2.5 && min(v.score,hLine.score)>1.2
let auto = both ? (v.angle+hLine.angle)/2 : (v.score>1.45 ? v.angle : 0.0)
let roll = args.count>3 ? (Double(args[3]) ?? auto) : auto
guard roll.isFinite && abs(roll)<=18 else { stop("補正角が範囲外です") }
print(String(format:"vertical %.2f (%.2f) horizontal %.2f (%.2f) roll %.2f deg",v.angle,v.score,hLine.angle,hLine.score,roll))
if args.count<3 { exit(0) }
let target=URL(fileURLWithPath:args[2])
guard !FileManager.default.fileExists(atPath:target.path) else { stop("保存先に同名の写真があります") }
if abs(roll)<0.15 {
    try FileManager.default.copyItem(at:URL(fileURLWithPath:args[1]),to:target)
    exit(0)
}
let t=roll*Double.pi/180
let zoom=(abs(cos(t))+Double(w)/Double(h)*abs(sin(t))) * 1.004
guard let out=CGContext(data:nil,width:w,height:h,bitsPerComponent:8,bytesPerRow:0,
   space:CGColorSpace(name:CGColorSpace.sRGB)!,bitmapInfo:CGImageAlphaInfo.noneSkipLast.rawValue) else {stop("画像を作成できません")}
out.interpolationQuality = .high
out.translateBy(x:Double(w)/2,y:Double(h)/2)
out.rotate(by:t)
out.scaleBy(x:zoom,y:zoom)
out.draw(frame,in:CGRect(x:-w/2,y:-h/2,width:w,height:h))
guard let image=out.makeImage(), let dest=CGImageDestinationCreateWithURL(target as CFURL, UTType.jpeg.identifier as CFString,1,nil) else {stop("保存先を開けません")}
CGImageDestinationAddImage(dest,image,[kCGImageDestinationLossyCompressionQuality:0.96] as CFDictionary)
guard CGImageDestinationFinalize(dest) else {stop("写真を保存できません")}
