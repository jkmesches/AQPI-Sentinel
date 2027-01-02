// hls.js ships types for its full build only. The light one is the same player
// without subtitles, separate audio, and encryption.
declare module 'hls.js/light' {
	export { default } from 'hls.js';
}
