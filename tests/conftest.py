import os

import pykingenie
import pytest

os.environ.setdefault("MCP_PYKINGENIE_SKIP_USER_DATA_INIT", "1")

import mcp_pykingenie.config as config
import mcp_pykingenie.server as server
import mcp_pykingenie.tools._pykingenie as pykingenie_tools
import mcp_pykingenie.tools._plotting_xy as plotting_xy_tools


pytest_plugins = ("pytest_asyncio",)


@pytest.fixture(autouse=True)
def reset_kinetics_analyzer(tmp_path):
    """Reset shared server/tool analyzer state before each test."""
    analyzer = pykingenie.KineticsAnalyzer()

    data_dir_path = tmp_path / "user_data"
    data_dir_path.mkdir()
    data_dir = str(data_dir_path)

    # Reset analyzer state.
    server.PY_KINETICS = analyzer
    pykingenie_tools.PY_KINETICS = analyzer

    # Redirect generated files to the temporary test directory.
    server.DATA_DIR = data_dir
    pykingenie_tools.DATA_DIR = data_dir

    # Restore the shared XY plot settings.
    plotting_xy_tools.reset_xy_configs()

    yield


@pytest.fixture
def prepared():
    kg = pykingenie_tools
    kg.load_octet_example()
    kg.align_association()
    kg.align_dissociation()
    kg.subtract_reference(reference_sensor="H1")
    rows = kg.obtain_sample_info_table()[:8]
    for row in rows:
        row["Select"] = True
    kg.initiate_fitting_datasets(rows)
    return kg.PY_KINETICS
