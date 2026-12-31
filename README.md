# mcp_pykingenie

[![Tests][badge-tests]][tests]
[![Read the Docs][badge-docs]][documentation]

[badge-tests]: https://img.shields.io/github/actions/workflow/status/osvalB/mcp_pykingenie/test.yaml?branch=main&label=tests
[badge-docs]: https://img.shields.io/badge/docs-read%20the%20documentation-0A66C2?logo=readthedocs&logoColor=white

This repository contains a local MCP server for the analysis of surface-based binding kinetics data from Octet and Gator experiments.
It is based on the Python package [pykingenie](https://github.com/osvalB/pykingenie).

## Demo videos

- [Example with Visual Studio Code](https://drive.google.com/file/d/1PtUdFNThLG6F2T55cUc4p69JeCwhSrNs/view?usp=drive_link)
- [Example with Claude](https://drive.google.com/file/d/1iXqUMakI-m5Vrpya-cI7e0YT6krsfvbn/view?usp=drive_link)

## Installation

We recommend running mcp_pykingenie with [uv][].

### Run from the command line

```bash
uvx mcp_pykingenie
```

By default, generated plots and relative-path input data are stored in
`~/user_data_mcp_pykingenie/<YYYY-MM-DD>/`. To choose a different results
folder, set `RESULTS_DIR` before starting the server. Use the `print_data_dir`
MCP tool to inspect the active output folder for a running server.

```bash
RESULTS_DIR=~/Documents/user_data_mcp_pykingenie uvx mcp_pykingenie
```

### Configure an MCP client

Add the server to any MCP-compatible client that supports the `mcpServers`
configuration format:

```json
{
  "mcpServers": {
    "mcp_pykingenie": {
      "command": "uvx",
      "args": ["mcp_pykingenie"],
      "env": {
        "RESULTS_DIR": "/absolute/path/to/results-folder"
      }
    }
  }
}
```

After updating the configuration, restart the MCP client so it can launch the
server.

If you want to run directly from the Git repository:

```json
{
  "mcpServers": {
    "mcp_pykingenie": {
      "command": "uvx",
      "args": ["git+https://github.com/osvalB/mcp_pykingenie.git@main"]
    }
  }
}
```

#### Claude Desktop

In Claude Desktop, open **Settings**, go to **Developer**, and click
**Edit Config**. Add `mcp_pykingenie` to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "mcp_pykingenie": {
      "command": "uvx",
      "args": ["mcp_pykingenie"],
      "env": {
        "RESULTS_DIR": "/Users/your-name/Documents/user_data_mcp_pykingenie"
      }
    }
  }
}
```

Claude Desktop stores this file at:

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

Save the file, then fully quit and reopen Claude Desktop.

### Local development

To run the server from a local checkout, use an absolute path to the repository:

```json
{
  "mcpServers": {
    "mcp_pykingenie": {
      "command": "uvx",
      "args": [
        "--refresh",
        "--from",
        "/absolute/path/to/mcp_pykingenie",
        "mcp_pykingenie"
      ]
    }
  }
}
```

If you want to reuse the checkout's existing environment, run it through `uv`:

```json
{
  "mcpServers": {
    "mcp_pykingenie": {
      "command": "uv",
      "args": ["run", "--directory", "/absolute/path/to/mcp_pykingenie", "mcp_pykingenie"]
    }
  }
}
```

For HTTP transport during development:

```bash
uv run mcp_pykingenie -t http -p 8000
```

### Install with pip

```bash
pip install --user mcp_pykingenie
```

Then run the server with:

```bash
mcp_pykingenie
```

If your shell cannot find the command, make sure your user-level Python scripts
directory is on `PATH`.

### Install from source

```bash
git clone https://github.com/osvalB/mcp_pykingenie.git
cd mcp_pykingenie
uv sync --extra dev --extra doc --extra test
```

Run tests with:

```bash
uv run pytest
```

Build the documentation with:

```bash
uv run --extra doc make -C docs html
```

## Example workflow

Once connected through your MCP client, ask your AI assistant to run a flow like:

```text
1. load the Octet example experiment
2. align the association phase
3. align the dissociation phase
4. subtract the sensor H1
5. plot all the steps
6. show me the sample information
7. create a fitting dataset using sample wt - imd
8. check eligibility and fit one-to-one kinetics if possible
9. plot the fitted curves and explain any post-fit warnings
10. assess uncertainty with leave-one-out and RSS where applicable
```

## Surface quality control

PyKinGenie 1.2.2 or later checks eligibility before fitting and reviews
converged kinetic and steady-state fits automatically. Start with
`get_surface_qc_flags` for one row per SampleID. Read `overall_qc` alongside
`fit_status`. Before fitting, a pass means the sample is eligible.
Set `return_details=true` for individual flags and use `get_qc_results`
for measurements, reasons and saved decisions.

Multi-cycle dose-order warnings allow kinetic fitting. A failure in any
Smax group blocks it. Single-cycle kinetic QC uses the total response
relative to the cycle baseline. The incremental association error helps
interpret each injection without affecting the verdict.

For uncertainty, `calc_leave_one_out_errors` measures sensitivity to omitted curves and
`calc_rss_errors` profiles kinetic confidence intervals. Steady-state fits
already include RSS profiles. By default, only traces that pass the
equilibrium check contribute to a steady-state fit. The plot marks
excluded measurements and the fit summary explains each exclusion.

See the [QC guide](docs/surface-qc.rst) for settings, response formats and
examples. Run the [Octet example](examples/surface_qc.py) from a checkout
with `uv run python examples/surface_qc.py`.

## XY plots

The plotting tools (`plot_sample_plate_info`, `plot_traces_with_all_steps`,
`plot_kinetic_traces`, `plot_steady_state`, `plot_kinetics_residuals`,
`plot_steady_state_residuals`) use PyKinGenie's XY plotting
helpers. Their appearance
is controlled by shared settings that you can change in plain language, for
example "make the XY plots 800 px wide and save them as SVG" or "color the
kinetic traces with the blue palette". The assistant uses
`update_xy_plot_config`, `update_xy_axis_config`, `update_xy_layout_config`,
`update_xy_legend_config` and `update_xy_trace_config`; `get_xy_plot_configs`
shows the current settings and `reset_xy_plot_configs` restores the defaults.

## Importing data

Use `print_data_dir` to see the active MCP data directory. Import tools accept
absolute paths, or paths relative to that directory.

- Download the bundled Octet BLI example data:
  [`octet_bli_example_data.zip`](docs/_static/downloads/octet_bli_example_data.zip).
- `import_octet_experiment`: pass a folder containing Octet `.frd` files and
  sample plate metadata.
- `import_gator_experiment`: pass a Gator folder or `.zip` archive containing
  channel CSV files plus `Setting.ini` and `ExperimentStep.ini`.
- `import_kingenie_surface_csv`: pass a surface-simulation CSV with trace
  columns such as `Time`, `Signal`, `Smax`, and
  `Analyte_concentration_micromolar_constant`.
- `load_octet_example`: load the packaged example to test the workflow.

## Contact

If you found a bug, please use the [issue tracker][].

## Citation

If you use `mcp_pykingenie`, please cite it as:

Burastero, O. (2026). `mcp_pykingenie` (Version 1.2.2) [Computer software].
GitHub. https://github.com/osvalB/mcp_pykingenie

```bibtex
@software{burastero_2026_mcp_pykingenie,
  author = {Burastero, Osvaldo},
  title = {mcp_pykingenie},
  version = {1.2.2},
  year = {2026},
  url = {https://github.com/osvalB/mcp_pykingenie}
}
```

[uv]: https://github.com/astral-sh/uv
[issue tracker]: https://github.com/osvalB/mcp_pykingenie/issues
[tests]: https://github.com/osvalB/mcp_pykingenie/actions/workflows/test.yaml
[documentation]: https://osvalb.github.io/mcp_pykingenie/
[api documentation]: https://osvalb.github.io/mcp_pykingenie/modules.html
[pypi]: https://pypi.org/project/mcp_pykingenie
