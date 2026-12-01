export function terminalAppearance({mobile=false}={}) {
  const background='#183447';
  return mobile
    ? {background,foreground:'#eeeae0',cursor:'#ffc648',selectionBackground:'#564a2a'}
    : {background,foreground:'#dce6f0',cursor:'#b9dbef',selectionBackground:'#406584'};
}
