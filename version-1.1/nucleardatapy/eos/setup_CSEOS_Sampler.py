import os
import copy
import gzip
import json
import numpy as np
from scipy.interpolate import CubicSpline
import nucleardatapy as nuda
import matplotlib.pyplot as plt

def to_json(obj):
    if hasattr(obj, "tolist"):
        return obj.tolist()
    if isinstance(obj, dict):
        return {k: to_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_json(v) for v in obj]
    if isinstance(obj, np.generic):
        return obj.item()
    return obj


def build_one_eos(args):
    eos_id, eos_layers, eos_kwargs = args

    try:
        eos = nuda.eos.setupCSEoS(eos_object=eos_layers, full_outputs=False, **eos_kwargs )
        eos.Final_EoS()

        keys = ("den_tr", "pre_tr", "eps_tr", "cs2_tr",
            "den_unit", "pre_unit", "eps_unit", "cs2_unit",
            "den_random_extrapolation", "cs2_random_extrapolation",
            "den_tot", "pre_tot", "eps_tot", "cs2_tot")

        data = {k: to_json(getattr(eos, k))  for k in keys if hasattr(eos, k) }

        required = ("den_tot", "pre_tot", "eps_tot", "cs2_tot")

        if any(k not in data or data[k] is None for k in required):
            raise ValueError("Missing required EoS arrays.")

        return eos_id, data, None

    except Exception as exc:
        return eos_id, None, f"{type(exc).__name__}: {exc}"




def load_eos_metadata(metadata):
    """Load metadata from a dictionary or JSON/JSON.GZ/JSONL file."""

    if isinstance(metadata, dict):
        return metadata

    if not isinstance(metadata, str):
        raise TypeError("metadata must be a dictionary or a file path.")

    if metadata.endswith(".json.gz"):
        with gzip.open(metadata, "rt") as f:
            return json.load(f)

    if metadata.endswith(".jsonl.gz"):
        with gzip.open(metadata, "rt") as f:
            records = [json.loads(line) for line in f if line.strip()]

    elif metadata.endswith(".jsonl"):
        with open(metadata, "rt") as f:
            records = [json.loads(line) for line in f if line.strip()]

    elif metadata.endswith(".json"):
        with open(metadata, "rt") as f:
            return json.load(f)

    else:
        raise ValueError("Supported metadata formats: .json, .json.gz, .jsonl, .jsonl.gz")

    result = {}

    for i, record in enumerate(records):

        if "eos_id" in record:
            eos_id = record["eos_id"]
            result[eos_id] = (record if "eos_layers" in record else {"eos_layers": record})

        elif len(record) == 1:
            eos_id, info = next(iter(record.items()))
            result[eos_id] = info

        else:
            result[f"eos_{i}"] = record

    return result


def flatten_parameters(dictionary, prefix=""):
    """Flatten nested dictionaries into parameter-name/value pairs."""

    result = {}

    for key, value in dictionary.items():

        name = f"{prefix}.{key}" if prefix else str(key)

        if isinstance(value, dict):
            result.update(flatten_parameters(value, name))

        elif isinstance(value, (int, float, np.number)) and not isinstance(value, bool):
            result[name] = float(value)

    return result




def interpolate_eos(x, y, grid, loglog=False):

    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    grid = np.asarray(grid, dtype=float)

    valid = np.isfinite(x) & np.isfinite(y)

    if loglog:
        valid &= (x > 0) & (y > 0)

    x, y = x[valid], y[valid]

    if len(x) < 3:
        return np.full_like(grid, np.nan, dtype=float)

    order = np.argsort(x)
    x, y = x[order], y[order]

    # Remove duplicate x values
    x, indices = np.unique(x, return_index=True)
    y = y[indices]

    if len(x) < 3:
        return np.full_like(grid, np.nan, dtype=float)

    # Cubic spline interpolation
    if loglog:
        spline = CubicSpline(np.log10(x), np.log10(y))
        result = 10**spline(np.log10(grid))
    else:
        spline = CubicSpline(x, y)
        result = spline(grid)

    # No extrapolation
    result[(grid < x.min()) | (grid > x.max())] = np.nan

    return result
















class CSEOSSampler:

    def __init__(self,eos_object,sampling_layers=None,eos_metadata=None,sampler_seed=None,**kwargs):

        self.eos_object = copy.deepcopy(eos_object)
        self.rng = np.random.default_rng(sampler_seed)
        
        if eos_metadata is None and sampling_layers is None:
            raise ValueError("Need Sampling_layers info or an eos_metadata")

        
        self.kwargs = kwargs

        self.metadata = {}
        self.eos_data = {}
        self.failures = {}

        self.n_attempts = 0
        self.n_success = 0

        if eos_metadata is not None:
            self.metadata = load_eos_metadata(eos_metadata)
        
        if sampling_layers is not None:
            self.sampling_layers = self._normalize_sampling_layers(sampling_layers)

        self._validate_sampling()
            
        

    # --------------------------------------------------
    # Normalize input configuration
    # --------------------------------------------------

    @staticmethod
    def normalize_name(name):
        return str(name).strip().lower().replace("-", "_").replace(" ", "_")

    def _normalize_sampling_layers(self, sampling_layers):

        normalized = {}

        for layer, config in sampling_layers.items():

            layer = self.normalize_name(layer)

            if isinstance(config, str):
                config = {"model": config}

            config = copy.deepcopy(config)

            model = self.normalize_name(config["model"])

            aliases = { "qmlinear": "qm_linear",  "mit": "mit",   "csmrandom": "csm_random" }

            config["model"] = aliases.get(model, model)

            if "type" in config:
                config["type"] = str(config["type"]).strip().upper()

            parameters = config.get("model_parameters", {})
            parameters.update(config.get("sampling_parameters", {}))
            config["sampling_parameters"] = parameters

            normalized[layer] = config

        return normalized

    # --------------------------------------------------
    # Validation
    # --------------------------------------------------

    def _validate_sampling(self):

        supported = {"outer_core": ["csm_random"],"inner_core": ["qm_linear"]}

        for layer, config in self.sampling_layers.items():

            if layer not in supported:
                raise ValueError(f"Unknown sampling layer: {layer}")

            if config["model"] not in supported[layer]:
                raise NotImplementedError(f"Model {config['model']} is not implemented for {layer}.")

            # Only outer_core must already exist in eos_object
            if layer == "outer_core" and layer not in self.eos_object:
                raise ValueError(f"{layer} is missing from eos_object.")

    # --------------------------------------------------
    # Parameter sampling
    # --------------------------------------------------

    def sample_parameter(self, value):

        if isinstance(value, (tuple, list)) and len(value) == 2:
            return float(self.rng.uniform(value[0], value[1]))

        if isinstance(value, (int, float, np.number)):
            return float(value)

        return value

    def sample_parameters(self, parameters):
        return {key: self.sample_parameter(value) for key, value in parameters.items()}

    # --------------------------------------------------
    # Sampling functions
    # --------------------------------------------------

    def sample_csm_random(self, eos_layers, config):

        sampling_parameters = config.get("sampling_parameters", {}).copy()

        # Seed priority: kwargs > sampling_parameters > random
        csm_seed = self.kwargs.get("csm_seed")

        if csm_seed is None:
            csm_seed = sampling_parameters.pop("seed", None)
        else:
            sampling_parameters.pop("seed", None)

        if csm_seed is None:
            csm_seed = int(self.rng.integers(0, 2**32 - 1))

        layer = eos_layers["outer_core"]
        layer["extrapolation_function"] = "csm_random"

        extrap_params = layer.setdefault("extrapolation_parameters", {})
        extrap_params.update(self.sample_parameters(sampling_parameters))
        extrap_params["seed"] = int(csm_seed)

        return eos_layers

    def sample_qm_linear(self, eos_layers, config):

        layer = eos_layers.setdefault("inner_core", {})
        phase1 = layer.setdefault("phase1", {})
        phase1["type"] = "QM"
        phase1["model"] = "QM_linear"
        parameters = phase1.setdefault("parameters", {})
        parameters.update(self.sample_parameters(config.get("sampling_parameters", {})))
        if "npoints" in self.kwargs:
            parameters["npoints"] = self.kwargs["npoints"]

        return eos_layers

    # --------------------------------------------------
    # Generate complete EoS layers
    # --------------------------------------------------

    def generate_eos_layers(self):

        eos_layers = copy.deepcopy(self.eos_object)

        for layer, config in self.sampling_layers.items():

            model = config["model"]

            if layer == "outer_core" and model == "csm_random":
                self.sample_csm_random(eos_layers, config)

            elif layer == "inner_core" and model == "qm_linear":
                self.sample_qm_linear(eos_layers, config)

        return eos_layers

    # --------------------------------------------------
    # Generate metadata for a batch of EoSs
    # --------------------------------------------------

    def generate_metadata(self, n_eos, start_index=0):

        metadata = {}

        for i in range(start_index, start_index + n_eos):

            eos_id = f"eos_{i}"
            eos_layers = self.generate_eos_layers()

            metadata[eos_id] = {"eos_layers": eos_layers}

        return metadata

    # --------------------------------------------------
    # Build EoSs until the target is reached
    # --------------------------------------------------

    def sample( self,   n_eos,  nmax_iteration=None,   mpi=False,  n_workers=None,   batch_size=None):
    
        if self.metadata:
            if not self.eos_data:
                self.get_eos_from_metadata(eos_metadata=self.metadata, mpi=mpi,n_workers=n_workers  )
            return self.metadata, self.eos_data

        if n_eos <= 0:
            raise ValueError("n_eos must be positive.")

        if nmax_iteration is not None and nmax_iteration <= 0:
            raise ValueError("nmax_iteration must be positive or None.")

        # Reset results
        self.metadata = {}
        self.eos_data = {}
        self.failures = {}

        self.n_attempts = 0
        self.n_success = 0

        # Multiprocessing setup
        if mpi:
            try:
                import multiprocessing as mp

                workers = n_workers or (os.cpu_count() or 1)

                if batch_size is None:
                    batch_size = workers

                pool = mp.Pool(processes=workers)
            except:
                raise ImportError(" multiprocessing is not available.Use mpi=False or install it for mpi : pip (or conda) install multiprocessing")from exc

        else:
            pool = None

            if batch_size is None:
                batch_size = 1

        if batch_size <= 0:
            raise ValueError("batch_size must be positive.")

        # PT_Method is passed to setupCSEoS
        eos_kwargs = {  key: value    for key, value in self.kwargs.items()   if key == "PT_Method"   }

        try:

            while len(self.eos_data) < n_eos:

                # Check maximum number of attempts
                if ( nmax_iteration is not None   and self.n_attempts >= nmax_iteration ):
                    break

                
                remaining = batch_size

                if nmax_iteration is not None:
                    remaining = min(remaining,nmax_iteration - self.n_attempts )

                
                generated_metadata = self.generate_metadata(remaining,  start_index=self.n_attempts )

                args = [(eos_id, info["eos_layers"], eos_kwargs)   for eos_id, info in generated_metadata.items() ]

                # Evaluate the batch
                if pool is not None:
                    results = pool.map(build_one_eos, args)
                else:
                    results = [ build_one_eos(arg) for arg in args ]

                # Count all attempts in this batch
                self.n_attempts += len(args)

                # Retain ALL successful EoSs
                for eos_id, data, error in results:

                    if error is not None:
                        self.failures[eos_id] = error
                        continue

                    self.metadata[eos_id] = generated_metadata[eos_id]
                    self.eos_data[eos_id] = data

                self.n_success = len(self.eos_data)

                print(f"Attempts: {self.n_attempts} | "
                        f"Successful: {self.n_success} | "
                        f"Failed: {len(self.failures)}")

        finally:
            if pool is not None:
                pool.close()
                pool.join()

        print("\nSampling completed.")
        print(f"Total attempts: {self.n_attempts}")
        print(f"Successful EoSs: {self.n_success}")
        print(f"Failed EoSs: {len(self.failures)}")

        if self.n_success < n_eos:
            print(f"WARNING: Requested {n_eos} successful EoSs, \n but obtained only {self.n_success}.")

        return self.metadata, self.eos_data

    # --------------------------------------------------
    # Save metadata and EoS data separately
    # --------------------------------------------------

    def save(self, output_folder="output", fname="random_eos"):

        os.makedirs(output_folder, exist_ok=True)

        metadata_file = os.path.join(output_folder, f"{fname}_metadata.json.gz")

        data_file = os.path.join(output_folder, f"{fname}_data.json.gz")

        with gzip.open(metadata_file, "wt") as f:
            json.dump(self.metadata, f)

        with gzip.open(data_file, "wt") as f:
            json.dump(self.eos_data, f)

        print(f"Metadata: {metadata_file}")
        print(f"EoS data: {data_file}")
        
        
    def get_eos_from_metadata(self, eos_metadata=None, mpi=True, n_workers=None):

        # No metadata supplied: return previously calculated EoSs
        if eos_metadata is None:

            if self.eos_data:
                return self.eos_data

            raise ValueError( "No EoS data available. Provide a metadata file or initialize and sample the CSEOSSampler first.")

        metadata = load_eos_metadata(eos_metadata)

        args = []

        for eos_id, info in metadata.items():

            if "eos_layers" not in info:
                raise ValueError(f"Missing eos_layers for {eos_id} in metadata.")

            args.append((eos_id,info["eos_layers"], { key: value for key, value in self.kwargs.items()  if key == "PT_Method"} ))

        if mpi and len(args) > 1:

            try:
                import multiprocessing as mp

                workers = n_workers or min(len(args), os.cpu_count() or 1)

                with mp.Pool(processes=workers) as pool:
                    results = pool.map(build_one_eos, args)
            except:
                raise ImportError(" multiprocessing is not available.Use mpi=False or install it for mpi : pip (or conda) install multiprocessing")from exc

        else:
            results = [build_one_eos(arg) for arg in args]

        # Retain successful EoSs
        self.metadata = {}
        self.eos_data = {}
        self.failures = {}

        for eos_id, data, error in results:

            if error is not None:
                self.failures[eos_id] = error
                continue

            self.metadata[eos_id] = metadata[eos_id]
            self.eos_data[eos_id] = data

        self.n_attempts = len(args)
        self.n_success = len(self.eos_data)

        print(f"Reconstructed EoSs: {self.n_success}/{self.n_attempts}")
        print(f"Failed EoSs: {len(self.failures)}")

        return self.eos_data
        
    def print_output(self, n_eos=10):

        print("\n========== CSEOSSampler ==========")
        self.sample(n_eos=n_eos,mpi=False)

        print(f"Requested successful EoSs : {n_eos}")
        print(f"Total attempts             : {self.n_attempts}")
        print(f"Successful EoSs            : {len(self.eos_data)}")
        print(f"Failed EoSs                : {len(self.failures)}")

        if self.n_attempts > 0:
            efficiency = 100 * len(self.eos_data) / self.n_attempts
            print(f"Success rate               : {efficiency:.2f}%")

        if self.failures:
            print("\nFailure summary:")

            error_counts = {}

            for error in self.failures.values():
                error_type = error.split(":")[0]
                error_counts[error_type] = error_counts.get(error_type, 0) + 1

            for error, count in error_counts.items():
                print(f"  {error}: {count}")
                
        self.save()
                
        print(f"Saved Metadata: {metadata_file}")
        print(f"Saved EoS data: {data_file}")

        print("===================================")
        
    def corner_parameters(self, figsize=None, **kwargs):

        if not self.metadata:
            raise ValueError("No metadata available. Sample or load EoSs first.")

        try:
            import corner
        except ImportError as exc:
            raise ImportError("The corner package is required. Install it using: pip install corner") from exc

        parameter_data = {}

        for info in self.metadata.values():

            parameters = flatten_parameters(info["eos_layers"])

            for key, value in parameters.items():
                parameter_data.setdefault(key, []).append(value)

        # Keep only parameters that vary
        varying = {}

        for key, values in parameter_data.items():

            values = np.asarray(values, dtype=float)
            values = values[np.isfinite(values)]

            if len(values) > 1 and not np.allclose(values, values[0]):
                varying[key] = values

        if not varying:
            raise ValueError("No varying numerical parameters found in metadata.")

        # Ensure equal sample lengths
        n = min(len(v) for v in varying.values())

        labels = list(varying.keys())
        samples = np.column_stack([varying[key][:n] for key in labels])

        fig = corner.corner(samples, labels=labels, show_titles=True,  title_fmt=".3g",    **kwargs )

        if figsize is not None:
            fig.set_size_inches(*figsize)
        plt.show()
        return fig
        
    def plot_EoS(self, credible=None, n_curves=10,xlim=None,ylim=None):

        if not self.eos_data:
            raise ValueError("No EoS data available.")

        #if credible is not None and credible not in (68, 90, 95):
            #raise ValueError("credible must be None, 68, 90 or 95.")

        rng = np.random.default_rng(100)

        eos_ids = list(self.eos_data.keys())
        n_plot = min(n_curves, len(eos_ids))

        selected = rng.choice(eos_ids, size=n_plot, replace=False)

        fig, ax = plt.subplots(figsize=(6, 4))

        # Individual EoS curves
        for eos_id in selected:

            data = self.eos_data[eos_id]

            eps = np.asarray(data["eps_tot"], dtype=float)
            pressure = np.asarray(data["pre_tot"], dtype=float)

            valid = (np.isfinite(eps) & np.isfinite(pressure) & (eps > 0) & (pressure > 0))

            ax.loglog(eps[valid], pressure[valid], alpha=0.45, lw=1 )
            
        if credible is not None:

            grid = np.geomspace(120, 1e4, 500)
            curves = []

            for data in self.eos_data.values():

                eps = data["eps_tot"]
                pressure = data["pre_tot"]

                curves.append( interpolate_eos(eps, pressure, grid, loglog=True))

            curves = np.asarray(curves)

            alpha = (100 - credible) / 2

            lower = np.nanpercentile(curves, alpha, axis=0)
            median = np.nanpercentile(curves, 50, axis=0)
            upper = np.nanpercentile(curves, 100 - alpha, axis=0)

            valid = (np.isfinite(lower) & np.isfinite(upper) & (lower > 0) & (upper > 0)    )
            ax.fill_between(grid[valid],lower[valid],upper[valid], alpha=0.25,  label=f"{credible}% SCI")

            

            ax.set_xlabel(r"$\varepsilon$ [MeV/fm$^3$]")
            ax.set_ylabel(r"$P$ [MeV/fm$^3$]")
            ax.set_title("Equation of State")
            if xlim:
                ax.set_xlim(*xlim)
            if ylim:
                ax.set_ylim(*ylim)

            ax.legend()
            ax.grid(alpha=0.2, which="both")            
            plt.show()
            credible_data= {'eps_grid':grid[valid],f"pre_{credible}_lo":lower[valid],f"pre_{credible}_up":upper[valid]}

        return fig, ax,credible_data
        
        
    def plot_cs2(self, credible=None, n_curves=10,fig=None,ax=None,color='tab:blue',xlim=None,ylim=None,save=True,fname='cs2_plot.png'):

        if not self.eos_data:
            raise ValueError("No EoS data available.")

        #if credible is not None and credible not in (68, 90, 95):
            #raise ValueError("credible must be None, 68, 90 or 95.")

        rng = np.random.default_rng(100)

        eos_ids = list(self.eos_data.keys())
        n_plot = min(n_curves, len(eos_ids))

        selected = rng.choice(eos_ids, size=n_plot, replace=False)
        if credible is not None:

            grid = np.linspace(0.2, 2.0, 100)
            curves = []

            for data in self.eos_data.values():

                den = data["den_tot"]
                cs2 = data["cs2_tot"]

                curves.append(    interpolate_eos(den, cs2, grid)    )

        curves = np.asarray(curves)

        alpha = (100 - credible) / 2
        lower = np.nanpercentile(curves, alpha, axis=0)
        median = np.nanpercentile(curves, 50, axis=0)
        upper = np.nanpercentile(curves, 100 - alpha, axis=0)

        valid_grid = np.isfinite(lower) & np.isfinite(upper)
        
        if ax is None:
            fig, ax = plt.subplots(figsize=(6,4))
            ax.plot(grid, median, lw=2, label="Median")

            # Individual EoS curves
            for eos_id in selected:

                data = self.eos_data[eos_id]

                den = np.asarray(data["den_tot"], dtype=float)
                cs2 = np.asarray(data["cs2_tot"], dtype=float)

                valid = np.isfinite(den) & np.isfinite(cs2) & (den > 0)

                ax.plot( den[valid], cs2[valid],  alpha=0.45, lw=1 )

   
        

        

        ax.fill_between(grid[valid_grid],lower[valid_grid],upper[valid_grid], alpha=0.25,color=color, label=f"{credible}% SCI"        )

       

        ax.set_xlabel(r"$n_B$ [fm$^{-3}$]")
        ax.set_ylabel(r"$c_s^2$")
        ax.set_title("Speed of Sound")
        if xlim:
            ax.set_xlim(*xlim)
        if ylim:
            ax.set_ylim(*ylim)

        ax.legend()
        ax.grid(alpha=0.2)
        if save:
            plt.savefig(fname, dpi=300, bbox_inches="tight")
        plt.close()

        
        #plt.show()
        credible_data={'den_grid':grid[valid_grid],f"cs2_{credible}_lo":lower[valid_grid],f"cs2_{credible}_up":upper[valid_grid]}

        return fig, ax,credible_data



