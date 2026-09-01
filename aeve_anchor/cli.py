import click
from aeve_anchor.edit_applier import apply_edit

@click.command()
@click.option('--file', required=True, type=click.Path(exists=True))
@click.option('--lang', required=True)
@click.option('--marker', required=True)
@click.option('--new-code', required=True, help="Path to file containing new code, or inline string")
@click.option('--last-known', required=True, help="Path to file containing last known code, or inline string")
def main(file, lang, marker, new_code, last_known):
    try:
        with open(new_code, 'r', encoding='utf-8') as f:
            new_code_val = f.read()
    except OSError:
        new_code_val = new_code
        
    try:
        with open(last_known, 'r', encoding='utf-8') as f:
            last_known_val = f.read()
    except OSError:
        last_known_val = last_known
        
    def confirm(fuzzy_res):
        click.echo(f"Match ambiguous for marker '{marker}'.")
        match = fuzzy_res.suggested_match
        if match:
            click.echo(f"Did you mean '{match.qualified_name}' at line {match.unit_start_line}?")
            return click.confirm("Confirm replacement?", default=False)
        return False
        
    res = apply_edit(file, lang, marker, new_code_val, last_known_val, confirm)
    
    if res.status == "applied":
        click.secho("Edit applied successfully.", fg="green")
    else:
        click.secho(f"Edit failed: {res.reason}", fg="red")

if __name__ == "__main__":
    main()
