// Carry only known workspace routes across sign-in. The server still checks workspace access.
export function workFragment(hash) {
  return /^#(?:sales|procurement|general|monitor|run\/[a-f0-9]{32})$/.test(hash) ? hash : ''
}
