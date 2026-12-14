export function Icon({name, base = '/assets/'}: {name: string; base?: string}) {
  return <span className="icon"><img alt="" src={`${base}${name}.svg`}/></span>;
}
