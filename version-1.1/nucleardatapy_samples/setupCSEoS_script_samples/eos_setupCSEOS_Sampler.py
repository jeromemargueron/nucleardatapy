import nucleardatapy as nuda

# for mpi use mpirun -np Ncpus python script.py

param,model = "1998-APR", "VAR"
n_target=100
eos_layers = {"inner_crust": "1971-BBP",
              "outer_core": {"param": param, "model": "var",
                             "extrapolation_function": "csm_random",
                             "extrapolation_parameters": {"den_tr": 0.3, "den_max": 2.0,"density_mesh": "full_random"}}}
output_folder='eoss_test'
nuda.CSEOSSampler(eos_layers, n_target=n_target, nmax_iteration=None,output_folder=output_folder,fname=f"{param}_EoSs_{n_target}",mpi=True)
