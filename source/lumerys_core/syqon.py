"""Explicit-run SyQon CLI bridge. No inference is triggered by preview/export."""
from dataclasses import dataclass, replace
from pathlib import Path
from functools import cached_property
import hashlib
import os
import signal
import sys
import subprocess
import tempfile
import uuid
import numpy as np

VERSION = '0.1.0-dev1'
STUDIO = 'studio-editor'
MODELS = {
    'parallax-nano': 'Parallax Nano · stellar correction / reduction / deblur · free',
    'parallax': 'Parallax · stellar correction / reduction / deblur · paid',
    'prism-essential': 'Prism Essential · denoise · included',
    'prism-advanced': 'Prism Advanced · denoise · paid',
    'prism-ultra': 'Prism Ultra · denoise · paid',
    'prism-max': 'Prism Max · denoise · paid',
    'axiom-mini': 'Axiom Mini · starless · free',
    'axiom': 'Axiom V4 · starless · paid',
    'deep-gradient': 'DeepGradient · background correction',
    STUDIO: 'Open SyQon Studio…',
}
AXIOM_MODELS = ('axiom-mini','axiom')
LINEAR_ONLY = {'prism-essential', 'prism-advanced', 'deep-gradient'}

@dataclass(frozen=True)
class SyqonSettings:
    model: str = 'parallax-nano'
    application: float = 1.0
    correction: bool = True
    reduction: bool = False
    deblur: bool = False
    reduction_level: float = 3.0
    deblur_strength: float = 0.45
    family: str = 'aesthetics'
    token: str = ''

    def __post_init__(self):
        import math,re
        if self.model not in MODELS or self.family not in ('aesthetics','classic'):
            raise ValueError('Unsupported SyQon model or family')
        for value,lo,hi in ((self.application,0,1),(self.reduction_level,0,10),(self.deblur_strength,0,1)):
            if type(value) not in (float,int) or not math.isfinite(value) or not lo <= value <= hi:
                raise ValueError('Invalid SyQon amount')
        if any(type(v) is not bool for v in (self.correction,self.reduction,self.deblur)):
            raise ValueError('Invalid Parallax stage switch')
        if not isinstance(self.token,str) or (self.token and not re.fullmatch('[0-9a-f]{32}',self.token)):
            raise ValueError('Invalid SyQon result identifier')

    def recipe(self):
        return replace(self, token='')


def discover_cli():
    candidates = [os.environ.get('SYQON_CLI_PATH')]
    if os.name == 'nt':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r'Software\Microsoft\Windows\CurrentVersion\App Paths\syqon-cli.exe') as key:
                candidates.append(winreg.QueryValue(key,None))
        except OSError:
            pass
        candidates.append(str(Path(os.environ.get('LOCALAPPDATA',''))/'Programs/SyQon Studio/syqon-cli.exe'))
    else:
        candidates += ['/Applications/SyQon Studio.app/Contents/MacOS/syqon-cli', str(Path.home()/'Applications/SyQon Studio.app/Contents/MacOS/syqon-cli')]
    return next((str(Path(p)) for p in candidates if p and Path(p).is_file()), '')


def check_cancel(event):
    if event.is_set():
        from .model import Cancelled
        raise Cancelled()


def validate_domain(settings, state):
    if state not in ('linear','nonlinear'):
        raise ValueError('Confirm Linear or Already non-linear in INPUT.')
    if settings.model in LINEAR_ONLY and state != 'linear':
        raise ValueError('This SyQon model requires linear input. Move it before the active stretch.')
    if settings.model.startswith('parallax') and not any((settings.correction,settings.reduction,settings.deblur)):
        raise ValueError('Enable at least one Parallax stage.')


def command(executable, settings, state, dtype, source, destination):
    validate_domain(settings,state)
    precision = 'f64' if np.dtype(dtype).itemsize == 8 else 'f32'
    if settings.model == STUDIO:
        return [str(executable),'--gui','--domain',state,'--precision',precision,str(source),str(destination)]
    args=[str(executable),'--model',settings.model,'--domain',state,'--precision',
          'f64' if np.dtype(dtype).itemsize==8 else 'f32','--application',str(settings.application)]
    if settings.model.startswith('parallax'):
        for name in ('correction','reduction','deblur'):
            args += ['--'+name,str(getattr(settings,name)).lower()]
        args += ['--reduction-level',str(settings.reduction_level),'--deblur-strength',str(settings.deblur_strength)]
        if settings.model=='parallax':args += ['--family',settings.family]
    if settings.model.startswith('axiom'):
        args += ['--axiom-stretch','auto' if state=='linear' else 'identity']
    return args+[str(source),str(destination)]


def studio_mask_folder():
    """Read only Studio's Star Mask folder. Never change its global preferences."""
    key = 'cliGui.starMaskFolder'
    if sys.platform == 'darwin':
        try:
            result = subprocess.run(['/usr/bin/defaults','read','com.syqon-ai.SyQon Studio',key],
                                    capture_output=True,text=True,timeout=2,check=False)
            raw = result.stdout.strip() if result.returncode == 0 else ''
        except (OSError,subprocess.TimeoutExpired):
            raw = ''
    elif os.name == 'nt':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r'Software\syqon-ai\SyQon Studio') as settings:
                raw,_ = winreg.QueryValueEx(settings,key)
        except OSError:
            raw = ''
    else:
        raw = ''
    folder=Path(raw).expanduser() if isinstance(raw,str) and raw else None
    return folder if folder is not None and folder.is_absolute() else None


def find_studio_stars(source, previous_folder):
    # The input stem contains a random run ID. Never reuse a previous job's stars
    # or look through unrelated FITS files in a user-selected folder.
    name=f'syqon_{source.stem}_stars.fits'
    for folder in dict.fromkeys((source.parent,studio_mask_folder(),previous_folder)):
        if folder is not None:
            candidate=folder/name
            if candidate.is_file() and not candidate.is_symlink():
                return candidate
    return None


def run(image, settings, state, executable, cancel, progress=lambda _:None, *, require_native_domain=False, collect_stars=False):
    from astropy.io import fits
    check_cancel(cancel)
    image=np.asarray(image)
    if image.ndim not in (2,3) or (image.ndim==3 and image.shape[-1]!=3) or min(image.shape[:2])<2 or image.dtype.kind!='f' or not np.isfinite(image).all():
        raise ValueError('SyQon requires a finite floating-point mono/RGB image.')
    validate_domain(settings,state)
    interactive = settings.model == STUDIO
    collect_stars = collect_stars and settings.model in AXIOM_MODELS
    if not executable or not Path(executable).is_file():
        raise ValueError('Select the installed SyQon CLI executable.')
    with tempfile.TemporaryDirectory(prefix='lumerys-syqon-') as folder:
        folder=Path(folder)
        destination=folder/'result.fits'
        source=folder/(f'lumerys_{uuid.uuid4().hex}.fits' if interactive else 'input.fits')
        previous_mask_folder=studio_mask_folder() if interactive else None
        disk=np.moveaxis(image,-1,0) if image.ndim==3 else image
        hdu = fits.PrimaryHDU(disk)
        if require_native_domain:
            hdu.header['ROWORDER'] = 'TOP-DOWN'
        if interactive:
            hdu.header['ROWORDER'] = 'TOP-DOWN'
            hdu.header['SYQSTATE'] = 'LINEAR' if state == 'linear' else 'NON_LINEAR'
        hdu.writeto(source)
        args=command(executable,settings,state,image.dtype,source,destination)
        star_file=folder/'stars.fits'
        if collect_stars:args[-2:-2]=['--stars-output',str(star_file)]
        progress('SyQon · '+settings.model+' · starting native inference…')
        env = None
        if require_native_domain or interactive:
            # Studio ships its own Qt. The host may force its own platform plugin.
            host_qt = {'QT_QPA_PLATFORM', 'QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH'}
            env = {key: value for key, value in os.environ.items() if key not in host_qt}
        own_group = interactive and os.name == 'posix'
        def terminate(child, force=False):
            if own_group:
                try:os.killpg(child.pid,signal.SIGKILL if force else signal.SIGTERM)
                except ProcessLookupError:pass
            elif force:child.kill()
            else:child.terminate()
        with (folder/'stdout.log').open('w') as stdout, (folder/'stderr.log').open('w') as stderr:
            with subprocess.Popen(args,cwd=folder,stdin=subprocess.DEVNULL,stdout=stdout,stderr=stderr,shell=False,env=env,start_new_session=own_group) as child:
                try:
                    last=''
                    while child.poll() is None:
                        if cancel.wait(.15):
                            terminate(child)
                            try:child.wait(timeout=5)
                            except subprocess.TimeoutExpired:terminate(child,force=True);child.wait()
                            check_cancel(cancel)
                        with (folder/'stderr.log').open() as log:
                            log.seek(0,2);log.seek(max(0,log.tell()-4096));tail=log.read().splitlines()
                        if tail and tail[-1]!=last:
                            last=tail[-1];progress('SyQon · '+last[-400:])
                finally:
                    if child.poll() is None:
                        terminate(child,force=True);child.wait()
                code=child.returncode
        check_cancel(cancel)
        if interactive and code == 20:
            from .model import Cancelled
            raise Cancelled()
        if code:
            message=(folder/'stderr.log').read_text(errors='replace')[-2500:]
            if code==4:message='Sign in and check model access in SyQon Studio. '+message
            raise ValueError(f'SyQon failed (exit {code}): {message}')
        # Studio 1.2.0 also emits diagnostics on stdout; only the final line is its result.
        lines=(folder/'stdout.log').read_text().strip().splitlines()
        reported=Path(lines[-1]) if lines else Path()
        if not reported.is_absolute() or reported.resolve() != destination.resolve() or not destination.is_file():
            raise ValueError('SyQon did not return the requested output file.')
        result, output_state = read_result(destination,image,state,
                                           strict=require_native_domain, interactive=interactive)
        if not interactive and not collect_stars:
            check_cancel(cancel)
            return result
        stars=None
        if interactive:star_file=find_studio_stars(source,previous_mask_folder)
        if star_file is not None and star_file.is_file():
            if star_file.is_symlink():
                raise ValueError('SyQon returned an unexpected stars file path.')
            # Validate the image, but retain the FITS file exactly as Studio saved
            # it, including its Screen-layer metadata. Do not mix it additively.
            read_result(star_file,image,output_state)
            stars=star_file.read_bytes()
        check_cancel(cancel)
        return SyqonOutput(result,output_state,stars)


def read_result(path,image,state,*,strict=False,interactive=False):
    from astropy.io import fits
    with fits.open(path,memmap=False) as hdus:
        hdu=next((h for h in hdus if h.is_image and h.data is not None),None)
        if hdu is None:raise ValueError('SyQon returned no image.')
        expected = 'LINEAR' if state == 'linear' else 'NON_LINEAR'
        header=hdu.header
        if strict:
            if (header.get('SYQSTATE') != expected
                    or header.get('SYQON_TRANSFER_FUNCTION') != expected
                    or header.get('SYQFLOAT') != 'NATIVE'):
                raise ValueError('SyQon did not confirm output in the native input tonal domain.')
            if header.get('ROWORDER') != 'TOP-DOWN':
                raise ValueError('SyQon returned an unexpected FITS row order.')
        if interactive:
            domains={'LINEAR':'linear','NON_LINEAR':'nonlinear','NONLINEAR':'nonlinear'}
            reported={domains[value] for key in ('SYQSTATE','SYQON_TRANSFER_FUNCTION')
                      if (value:=str(header.get(key,'')).upper().replace('-','_')) in domains}
            if len(reported)>1:raise ValueError('SyQon returned conflicting FITS tonal states.')
            if reported:state=reported.pop()
        result=np.array(hdu.data,copy=True)
        if interactive and str(header.get('ROWORDER','')).upper()=='BOTTOM-UP':
            result=np.flip(result,axis=-2)
    if image.ndim==3 and result.ndim==3 and result.shape[0]==3:
        result=np.moveaxis(result,0,-1)
    if image.ndim==2 and result.ndim==3 and result.shape[0]==1:result=result[0]
    if result.shape != image.shape or result.dtype.kind!='f' or not np.isfinite(result).all():
        raise ValueError('SyQon output has incompatible geometry, precision or non-finite pixels.')
    result=np.ascontiguousarray(result,dtype=image.dtype)
    if not np.isfinite(result).all():raise ValueError('SyQon output exceeds input precision.')
    result=np.frombuffer(result.tobytes(),dtype=result.dtype).reshape(result.shape)
    return result,state


@dataclass(frozen=True)
class SyqonOutput:
    image: np.ndarray
    state: str
    stars_fits: bytes | None


def image_digest(image):
    array=np.ascontiguousarray(image)
    digest=hashlib.sha256(f'{array.shape}/{array.dtype.str}'.encode())
    digest.update(memoryview(array).cast('B'))
    return digest.hexdigest()

@dataclass(frozen=True)
class SyqonResult:
    image: object
    stamp: str
    recipe: SyqonSettings
    state: str
    offset: tuple
    token: str
    stars_fits: bytes | None = None
    native_input: str = ''
    input_state: str = ''
    range_bounds: tuple | None = None

    def chain_pixels(self, pixels):
        """Map signed Studio output into the working range, not the saved FITS."""
        if self.range_bounds is None:
            return pixels
        low, high = self.range_bounds
        width = high - low
        out = np.empty_like(pixels)
        if width <= np.finfo(pixels.dtype).max:
            np.subtract(pixels, low, out=out)
            if width > 1:
                np.divide(out, width, out=out)
        else:
            # Scale before subtracting if the native range would overflow.
            unit = max(abs(low), abs(high))
            np.divide(pixels, unit, out=out)
            np.subtract(out, low / unit, out=out)
            np.divide(out, high / unit - low / unit, out=out)
        # Only protect against floating-point rounding at the endpoints.
        np.clip(out, 0, 1, out=out)
        return out

    @cached_property
    def stellar_pixels(self):
        from .star_recombine_inputs import load_studio_stars
        return load_studio_stars(self.stars_fits,self.image) if self.stars_fits else None

    @classmethod
    def capture(cls,image,stamp,settings,state,offset,*,native_input=None):
        if isinstance(image,SyqonOutput):
            bounds=None
            if settings.model==STUDIO and image.state=='linear':
                low=float(np.min(image.image))
                if low<0:bounds=(low,float(np.max(image.image)))
            return cls(image.image,stamp,settings.recipe(),image.state,tuple(offset),uuid.uuid4().hex,
                       image.stars_fits,image_digest(native_input),state,bounds)
        return cls(image,stamp,settings.recipe(),state,tuple(offset),uuid.uuid4().hex)


def valid_result(pipeline,state,input_settings,integrated,upstream,module):
    from .freeze import signature
    settings=module['settings']; result=pipeline.syqon_results.get(module['id'])
    if (result is not None and result.token==settings.token and result.recipe==settings.recipe()
            and result.stamp==signature(pipeline,state,input_settings,integrated,upstream)):
        return result
    return None
