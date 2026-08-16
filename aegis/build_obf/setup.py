import glob
from setuptools import setup, find_packages
from setuptools.command.build_py import build_py as _build_py
from wheel.bdist_wheel import bdist_wheel as _bdist_wheel
from Cython.Build import cythonize

class bdist_wheel_abi3(_bdist_wheel):
    def finalize_options(self):
        super().finalize_options()
        self.root_is_pure = False

class build_py_exclude_sources(_build_py):
    def build_module(self, module, module_file, package):
        if module_file.endswith("__init__.py"):
            return super().build_module(module, module_file, package)
        return (None, None)

py_files = glob.glob("aegis/**/*.py", recursive=True)
py_files = [f for f in py_files if not f.endswith("__init__.py")]

ext_modules = cythonize(
    py_files,
    compiler_directives={'language_level': "3", 'always_allow_keywords': True, 'annotation_typing': False},
)

setup(
    name="aegis-security-sdk",
    ext_modules=ext_modules,
    packages=find_packages(),
    package_data={'': ['*.pyd', '*.so', '*.dll']},
    include_package_data=True,
    cmdclass={
        'build_py': build_py_exclude_sources,
        'bdist_wheel': bdist_wheel_abi3,
    },
)
