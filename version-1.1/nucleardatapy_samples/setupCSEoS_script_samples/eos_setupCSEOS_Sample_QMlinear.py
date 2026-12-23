import nucleardatapy as nuda


param,model = "1998-APR", "VAR"
eos_layers = {"inner_crust": "1971-BBP","outer_core": { "param": param, "model": model }}
        
sampling_layers = {"inner_core": {"model": "QM_linear","sampling_parameters": {"den_tr_H":0.225,"alpha":(0.,1.),"delta_den":(0.001,0.5)}}}

sampler = nuda.eos.CSEOSSampler( eos_object=eos_layers, sampling_layers=sampling_layers)
metadata, eos_data = sampler.sample(n_eos=100,nmax_iteration=200,mpi=False)
output_folder='eoss_test_QM'
sampler.save(output_folder=output_folder,fname="QM_random_100")
sampler.plot_cs2(credible=90)
print(f"Successful EoSs: {len(eos_data)}")
print(f"Failed EoSs: {len(sampler.failures)}")

