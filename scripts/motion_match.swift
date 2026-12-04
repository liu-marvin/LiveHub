// macOS-only, offline sample builder for the three numbered LiveHub dance clips.
// 1. mkdir -p reports/motion-match-demo
// 2. swiftc -module-cache-path reports/motion-match-demo/module-cache scripts/motion_match.swift -o reports/motion-match-demo/motion_match
// 3. Run the binary with <output directory> <clips directory> to generate cut candidates.
// 4. Rerun with two zero-based candidate indices (e.g. 3 1) to export the MP4.
// The original clips and the active OBS stream are not changed.

import AVFoundation
import AppKit
import Vision

guard CommandLine.arguments.count == 3 || CommandLine.arguments.count == 5 else {
    fatalError("Usage: motion_match <output directory> <clips directory> [first-cut-index second-cut-index]")
}
let dir = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
let source = URL(fileURLWithPath: CommandLine.arguments[2], isDirectory: true)
let filenames = (0...2).map { String(format: "clip-%08d.mp4", $0) }
let assets = filenames.map { AVURLAsset(url: source.appendingPathComponent($0)) }
let metadata = try await assets.asyncTracks()
let sampleStep = 0.10
let jointNames: [VNHumanBodyPoseObservation.JointName] = [
    .nose, .neck, .leftShoulder, .rightShoulder, .leftElbow, .rightElbow,
    .leftWrist, .rightWrist, .leftHip, .rightHip, .leftKnee, .rightKnee,
    .leftAnkle, .rightAnkle
]
let weights: [Double] = [1.3, 1.25, 1.4, 1.4, 1.45, 1.45, 2.1, 2.1, 1, 1, 0.9, 0.9, 1, 1]
struct Pose {
    let t: Double
    let points: [CGPoint?]
}
struct Candidate: Codable {
    let a: Double
    let b: Double
    let score: Double
    let joints: Int
}
func generator(_ asset: AVAsset, size: Int) -> AVAssetImageGenerator {
    let g = AVAssetImageGenerator(asset: asset)
    g.appliesPreferredTrackTransform = true
    g.maximumSize = CGSize(width: size, height: size)
    g.requestedTimeToleranceBefore = .zero
    g.requestedTimeToleranceAfter = .zero
    return g
}
func poses(_ asset: AVAsset, from: Double, through: Double) async -> [Pose] {
    let g = generator(asset, size: 480)
    var output: [Pose] = []
    var t = from
    while t <= through {
        let time = CMTime(seconds: t, preferredTimescale: 600)
        if let frame = try? await g.image(at: time) {
            let req = VNDetectHumanBodyPoseRequest()
            let handler = VNImageRequestHandler(cgImage: frame.image, orientation: .up, options: [:])
            if (try? handler.perform([req])) != nil, let obs = req.results?.first {
                let points = jointNames.map { joint -> CGPoint? in
                    guard let pt = try? obs.recognizedPoint(joint), pt.confidence >= 0.25 else { return nil }
                    return pt.location
                }
                output.append(Pose(t: frame.actualTime.seconds, points: points))
            }
        }
        t += sampleStep
    }
    return output
}
func candidates(_ tail: [Pose], _ head: [Pose], duration: Double) -> [Candidate] {
    guard tail.count >= 3, head.count >= 3 else { return [] }
    var result: [Candidate] = []
    for i in 1..<(tail.count-1) {
        for k in 1..<(head.count-1) {
            let a = tail[i], b = head[k]
            // Vision coordinates are normalized independently on each image axis.
            var pose = 0.0, velocity = 0.0, total = 0.0, speedWeight = 0.0, n = 0
            for j in jointNames.indices {
                guard let p = a.points[j], let q = b.points[j] else { continue }
                let w = weights[j]
                pose += w * hypot(Double(p.x-q.x) * 0.6, Double(p.y-q.y))
                n += 1; total += w
                if let p0 = tail[i-1].points[j], let p1 = tail[i+1].points[j],
                   let q0 = head[k-1].points[j], let q1 = head[k+1].points[j] {
                    let da = max(0.06, tail[i+1].t - tail[i-1].t)
                    let db = max(0.06, head[k+1].t - head[k-1].t)
                    let dx = (Double(p1.x-p0.x)/da - Double(q1.x-q0.x)/db) * 0.6
                    let dy = Double(p1.y-p0.y)/da - Double(q1.y-q0.y)/db
                    velocity += w * hypot(dx,dy); speedWeight += w
                }
            }
            guard n >= 7, speedWeight > 0 else { continue }
            let cost = pose/total + 0.07*velocity/speedWeight
                + 0.0025*(duration - a.t + b.t) + 0.003*Double(jointNames.count-n)
            result.append(Candidate(a: a.t, b: b.t, score: cost, joints: n))
        }
    }
    var chosen: [Candidate] = []
    for item in result.sorted(by: { $0.score < $1.score }) {
        if chosen.allSatisfy({ abs($0.a-item.a) > 0.28 || abs($0.b-item.b) > 0.28 }) {
            chosen.append(item)
            if chosen.count == 5 { break }
        }
    }
    return chosen
}

if CommandLine.arguments.count == 3 {
    var all: [[Candidate]] = []
    for pair in 0...1 {
        let duration = metadata[pair].duration
        let tail = await poses(assets[pair], from: max(0, duration-5.5), through: duration-0.10)
        let head = await poses(assets[pair+1], from: 0, through: 6.0)
        let list = candidates(tail, head, duration: duration)
        print("Pair \(pair): \(tail.count) / \(head.count) poses; \(list)")
        all.append(list)
    }
    let data = try JSONEncoder().encode(all)
    try data.write(to: dir.appendingPathComponent("candidate-cuts.json"))
    let width = 1020, height = 440
    let sheet = NSImage(size: NSSize(width: width, height: height))
    sheet.lockFocus()
    NSColor.black.setFill()
    NSBezierPath(rect: NSRect(x: 0, y: 0, width: width, height: height)).fill()
    for pair in 0...1 {
        let genA = generator(assets[pair], size: 320)
        let genB = generator(assets[pair+1], size: 320)
        for (idx, row) in all[pair].enumerated() {
            for (j, (gen, t)) in [(genA,row.a),(genB,row.b)].enumerated() {
                let t0 = CMTime(seconds:t, preferredTimescale:600)
                if let frame = try? gen.copyCGImage(at:t0, actualTime:nil) {
                    let img = NSImage(cgImage:frame, size:.zero)
                    let x = idx*204 + j*100, y = (1-pair)*220+24
                    img.draw(in:NSRect(x:x,y:y,width:98,height:174))
                    let title = String(format: "%d%c %.2fs",idx+1,j==0 ? 65 : 66,t)
                    (title as NSString).draw(at:NSPoint(x:x+2,y:y-24),withAttributes:[
                        .foregroundColor:NSColor.white, .font:NSFont.monospacedSystemFont(ofSize:13,weight:.regular)])
                }
            }
        }
    }
    sheet.unlockFocus()
    if let tiff=sheet.tiffRepresentation,
       let png=NSBitmapImageRep(data:tiff)?.representation(using:.png,properties:[:]) {
        try png.write(to:dir.appendingPathComponent("candidate-poses.png"))
    }
} else {
    let candidate = try JSONDecoder().decode([[Candidate]].self, from: Data(contentsOf: dir.appendingPathComponent("candidate-cuts.json")))
    let selection = Array(CommandLine.arguments.dropFirst(3)).compactMap(Int.init)
    guard selection.count == 2, selection.enumerated().allSatisfy({ candidate[$0.offset].indices.contains($0.element) })
    else { fatalError("Pass two candidate indices, zero-based") }
    let ab = candidate[0][selection[0]], bc = candidate[1][selection[1]]
    let starts = [0.0, ab.b, bc.b]
    let ends = [ab.a + 1/max(metadata[0].fps, 24), bc.a + 1/max(metadata[1].fps,24), metadata[2].duration]
    let comp = AVMutableComposition()
    let video = comp.addMutableTrack(withMediaType:.video, preferredTrackID:kCMPersistentTrackID_Invalid)!
    let audio = comp.addMutableTrack(withMediaType:.audio, preferredTrackID:kCMPersistentTrackID_Invalid)!
    video.preferredTransform = try await metadata[0].video.load(.preferredTransform)
    var pos = CMTime.zero
    for i in assets.indices {
        let start = CMTime(seconds:starts[i],preferredTimescale:600)
        let duration = CMTime(seconds:ends[i]-starts[i],preferredTimescale:600)
        let range = CMTimeRange(start:start,duration:duration)
        try video.insertTimeRange(range, of:metadata[i].video, at:pos)
        if let track = try await assets[i].loadTracks(withMediaType:.audio).first {
            let available = try await track.load(.timeRange)
            let intersection = range.intersection(available)
            if intersection.duration.seconds > 0 {
                try audio.insertTimeRange(intersection,of:track,at:pos + (intersection.start - range.start))
            }
        }
        print(String(format:"%@: source %.3f–%.3f s, output %.3f s",filenames[i],starts[i],ends[i],pos.seconds))
        pos = pos + duration
    }
    let output = dir.appendingPathComponent("动作对齐样片.mp4")
    guard let exporter = AVAssetExportSession(asset:comp,presetName:AVAssetExportPresetHighestQuality) else { fatalError("Cannot create MP4 exporter") }
    try await exporter.export(to:output,as:.mp4)
    let rendered = AVURLAsset(url:output)
    let renderedDuration = try await rendered.load(.duration).seconds
    print("Exported \(renderedDuration) seconds to \(output.path)")
}
struct ClipInfo {
    let video: AVAssetTrack
    let duration: Double
    let fps: Double
}
extension Array where Element == AVURLAsset {
    func asyncTracks() async throws -> [ClipInfo] {
        var info: [ClipInfo] = []
        for asset in self {
            let track = try await asset.loadTracks(withMediaType:.video).first!
            let duration = try await asset.load(.duration).seconds
            let fps = Double(try await track.load(.nominalFrameRate))
            let size = try await track.load(.naturalSize)
            print("\(asset.url.lastPathComponent): \(size) at \(fps) fps, \(duration) s")
            info.append(ClipInfo(video:track,duration:duration,fps:fps))
        }
        return info
    }
}
