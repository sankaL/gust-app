#!/usr/bin/env bash
# Rebuilds frontend/ios/TinyASR.xcframework from the pinned TinyASR source.
# Needs git, a Rust toolchain (rustup), and Apple's command line tools. Full Xcode is not required.
set -euo pipefail

TINYASR_REPOSITORY="https://github.com/dkaraush/tinyasr"
TINYASR_COMMIT="388ffb2eb7d3ba39d9c6b39272f2d6a47b1dc454"
IOS_MINIMUM="16.0"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
output="$root/frontend/ios/TinyASR.xcframework"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

git init -q "$work/source"
# Model files in the repository are large and not needed here.
git -C "$work/source" remote add origin "$TINYASR_REPOSITORY"
git -C "$work/source" config remote.origin.promisor true
git -C "$work/source" config remote.origin.partialclonefilter blob:none
git -C "$work/source" sparse-checkout set --no-cone /src/ /include/ /Cargo.toml /LICENSE /README.md
git -C "$work/source" fetch -q --depth 1 --filter=blob:none origin "$TINYASR_COMMIT"
git -C "$work/source" checkout -q FETCH_HEAD

rustup target add aarch64-apple-ios aarch64-apple-ios-sim x86_64-apple-ios >/dev/null

# Only what the app calls stays visible; everything else is private to the object file.
symbols=(
  tinyasr_file_finish tinyasr_file_free tinyasr_file_new tinyasr_file_next tinyasr_file_push
  tinyasr_file_set_context tinyasr_free tinyasr_load tinyasr_version
)
printf '_%s\n' "${symbols[@]}" > "$work/exports.txt"
undefined=()
for symbol in "${symbols[@]}"; do undefined+=(-u "_$symbol"); done

build_slice() { # rust target, arch, platform
  (
    cd "$work/source"
    IPHONEOS_DEPLOYMENT_TARGET="$IOS_MINIMUM" CARGO_PROFILE_RELEASE_TRIM_PATHS=none \
      RUSTFLAGS="--remap-path-prefix=$work=/tinyasr" \
      cargo build --quiet --release --no-default-features --features c-api \
      --target "$1" --target-dir "$work/target-$1"
  )
  ld -r -arch "$2" -platform_version "$3" "$IOS_MINIMUM" "$IOS_MINIMUM" \
    -exported_symbols_list "$work/exports.txt" "${undefined[@]}" \
    "$work/target-$1/$1/release/libtinyasr.a" -o "$work/$1.o"
  strip -x -S "$work/$1.o"
  libtool -static -D -o "$work/$1.a" "$work/$1.o"
}

build_slice aarch64-apple-ios arm64 ios &
build_slice aarch64-apple-ios-sim arm64 ios-simulator &
build_slice x86_64-apple-ios x86_64 ios-simulator &
for job in $(jobs -p); do wait "$job"; done

rm -rf "$output"
for slice in ios-arm64 ios-arm64_x86_64-simulator; do
  mkdir -p "$output/$slice/Headers"
  cp "$work/source/include/tinyasr.h" "$output/$slice/Headers/"
  printf 'module TinyASR {\n  header "tinyasr.h"\n  export *\n}\n' \
    > "$output/$slice/Headers/module.modulemap"
done
cp "$work/aarch64-apple-ios.a" "$output/ios-arm64/libtinyasr.a"
lipo -create "$work/aarch64-apple-ios-sim.a" "$work/x86_64-apple-ios.a" \
  -output "$output/ios-arm64_x86_64-simulator/libtinyasr.a"
cp "$work/source/LICENSE" "$output/LICENSE"
cat > "$output/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>AvailableLibraries</key>
	<array>
		<dict>
			<key>BinaryPath</key>
			<string>libtinyasr.a</string>
			<key>HeadersPath</key>
			<string>Headers</string>
			<key>LibraryIdentifier</key>
			<string>ios-arm64</string>
			<key>LibraryPath</key>
			<string>libtinyasr.a</string>
			<key>SupportedArchitectures</key>
			<array>
				<string>arm64</string>
			</array>
			<key>SupportedPlatform</key>
			<string>ios</string>
		</dict>
		<dict>
			<key>BinaryPath</key>
			<string>libtinyasr.a</string>
			<key>HeadersPath</key>
			<string>Headers</string>
			<key>LibraryIdentifier</key>
			<string>ios-arm64_x86_64-simulator</string>
			<key>LibraryPath</key>
			<string>libtinyasr.a</string>
			<key>SupportedArchitectures</key>
			<array>
				<string>arm64</string>
				<string>x86_64</string>
			</array>
			<key>SupportedPlatform</key>
			<string>ios</string>
			<key>SupportedPlatformVariant</key>
			<string>simulator</string>
		</dict>
	</array>
	<key>CFBundlePackageType</key>
	<string>XFWK</string>
	<key>XCFrameworkFormatVersion</key>
	<string>1.0</string>
</dict>
</plist>
PLIST
plutil -lint "$output/Info.plist"
echo "Built $output from TinyASR $TINYASR_COMMIT"
