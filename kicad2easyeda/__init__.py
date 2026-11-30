"""Export KiCad projects (schematic + PCB) to EasyEDA Standard format."""

__version__ = '0.2.0'

from .project import ExportResult, export_project  # noqa: E402

__all__ = ['ExportResult', 'export_project', '__version__']
