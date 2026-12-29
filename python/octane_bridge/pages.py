# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Octane's own settings that Operandi's scene has no place for: the
kernel's depths and sampling, the camera imager (exposure, tone mapping,
denoiser), post processing and how the environment is used. Each page is
a kit panel (kit.toml: kernel, imager, passes, environment) that the render view's
buttons open; Apply sends the page and keeps it with the scene.

A field is (key, label, kind, default, node, pins, section). `pins` names
the Octane pin; "a|b" lists the names a pin has on different kernels, and
the service sets the first one the node has (op "nodepins", PROTOCOL.md).
Values are kept on the render camera's tag, else in settings.json in the
bridge folder, like the compositor's comps.
"""
import json
import os

TAG = "octane_settings"

# The defaults are Octane's own (path tracing kernel; read from Octane
# 2027.1). A node none of whose values differ from them is not sent until
# one does, so a kernel keeps its own defaults (direct lighting's depths).
# node -> (Octane node type, render target pin); the Kernel and the
# Environment are the bridge's own nodes, made by "settings" and
# "environment", so only their pins are set
NODES = {
    "Kernel": (None, None),
    "Environment": (None, None),
    "Imager": ("NT_IMAGER_CAMERA", "imager"),
    "Postproc": ("NT_POSTPROCESSING", "postproc"),
    "RenderLayer": ("NT_RENDER_LAYER", "renderLayer"),
    # made by the passes ("aovs"): only its pins
    "Render AOVs": (None, None),
    # the imager's denoiser and upsampler nodes (Octane 2026+): made with
    # the type a page value picks (TYPE_FROM), wired into the imager (OWNED)
    "Denoiser": (None, None),
    "Upsampler": (None, None),
}

# node -> (bridge node, its pin) the node is wired into instead of the render target
OWNED = {
    "Denoiser": ("Imager", "denoiserNode"),
    "Upsampler": ("Imager", "upsamplerNode"),
}

# node -> (page, key, Octane node type per choice index): the value picks the type
TYPE_FROM = {
    "Denoiser": ("imager", "denoiserType", ("NT_OCTANE_AI_DENOISER", "NT_OPEN_IMAGE_DENOISER")),
    "Upsampler": ("imager", "upsampler", ("NT_LINEAR_UPSAMPLER", "NT_LINEAR_UPSAMPLER", "NT_METALFX_UPSAMPLER")),
}

# A "choice" field's entries, in Octane's order (the value is the index).
CHOICES = {
    "adaptiveGroup": ("None", "2x2", "4x4"),
    "denoiserQuality": ("Fast", "Balanced", "High"),
    "denoiserType": ("Octane AI Denoiser", "Open Image Denoise"),
    "giMode": ("None", "Ambient Occlusion", "Diffuse"),
    "infoType": ("Geometric Normals", "Shading Normals", "Position", "Z-Depth", "Material ID",
                 "Texture Coordinates", "Texture Tangent", "Wireframe", "Vertex Normals",
                 "Object Layer ID", "Ambient Occlusion", "Motion Vector", "Render Layer ID",
                 "Render Layer Mask", "Light Pass ID", "Tangent Normal", "Opacity",
                 "Baking Group ID", "Roughness", "IOR", "Diffuse Filter", "Reflection Filter",
                 "Refraction Filter", "Transmission Filter", "Object Layer Color",
                 "Gaussian Splat", "Metalness"),
    "layerMode": ("Normal", "Hide Inactive Layers", "Only Side Effects", "Hide From Camera"),
    "lightIdAction": ("Enable", "Disable"),
    "order": ("Response, Gamma, LUT", "Gamma, Response, LUT", "LUT, Response, Gamma",
              "LUT, Gamma, Response", "Response, LUT, Gamma", "Gamma, LUT, Response"),
    "samplingMode": ("Distributed Rays", "Non-distributed with Pixel Filtering",
                     "Non-distributed without Pixel Filtering"),
    "skyModel": ("Old", "New", "Nishita", "Hosek"),
    "upsampler": ("None", "Linear", "MetalFX"),
    "upsamplePercent": ("100%", "66%", "50%", "33%", "25%"),
    "lightSampler": ("Power", "AI Light", "AI Light 2.0"),
    "whiteLight": ("Legacy (flat)", "D65"),
}

# The value Octane's pin takes for each entry, where it isn't the index.
CHOICE_VALUES = {
    "adaptiveGroup": (1, 2, 4),
    "giMode": (0, 3, 4),
    # Octane's info channel numbers: the list above is in their order, then
    # Gaussian Splat (25) and Metalness (28)
    "infoType": tuple(range(26)) + (28,),
    "order": (0, 5, 2, 3, 4, 1),
    # the imager's upsamplerEnabled
    "upsampler": (False, True, True),
}

# Fields that are sent only once they were set: their pins differ between
# kernels (and environments), so the default shown isn't every kernel's.
# Once sent, Octane Defaults sends the default shown.
SPARSE = frozenset((
    "adaptiveExposure", "adaptiveGroup", "aiLightUpdate", "causticBlur", "coherentRatio",
    "deepEnable", "deepPasses", "denoiseOnce", "denoisePrefilter",
    "denoiseVolume", "denoiserBlend", "denoiserQuality", "denoiserType", "depthSamples",
    "depthTolerance", "directImportance", "explorationStrength", "gatherRadius",
    "gatherSamples", "giMode", "glareAngle", "glareBlur", "glareRays", "infoMaxSamples",
    "infoType", "lensFlare", "lensFlareExtent", "lightIdAction", "maxDenoiserInterval",
    "maxOverlapping", "maxRejects", "maxSpeed", "maxSubd", "maxTonemapInterval",
    "mediumRadius", "minDenoiser", "minimizeTraffic", "nestedDielectrics",
    "northOffset", "order", "parallelSamples", "parallelism", "pathTermPower",
    "photonCount", "photonDepth", "photonExploration", "samplingMode", "scaleWithFilm",
    "skyModel", "skyPower", "spectralIntensity", "spectralShift", "specularDepthDl",
    "staticNoise", "sunIntensity", "sunSize", "tileSamples", "turbidity",
    "upsamplePercent", "upsampler", "lightSampler", "lightRays", "neuralCache", "lodBias", "uvMax", "whiteLight", "zDepthMax", "irradiance", "chromatic",
    "lightIds", "lightLinkInvert", "nrcTraining", "nrcSamples", "workChunk", "accurateColor",
    "aoAlphaShadows", "opacityThreshold", "uvSet", "bump", "backfaces", "toonAmbient",
))

# Text fields naming light IDs ("s e 1 3-5": sunlight, environment, light
# pass IDs 1 to 20), sent as Octane's bit mask (its LightPassMask enum)
LIGHT_ID_KEYS = frozenset(("lightIds", "lightLinkInvert"))

# Colour pins the page sets as one grey value (a panel field has no colour)
GREY_KEYS = frozenset(("toonAmbient",))

# the node name of the passes' fields: no Octane node of its own
PASSES = "Passes"

FIELDS = {
    "kernel": (
        # the service makes every kernel with 2048 (OPS.settings), so that is the default here
        ("maxSamples", "Max Samples", "count", 2048, "Kernel", "maxsamples", "Kernel"),
        ("diffuseDepth", "Diffuse Depth", "count", 8, "Kernel", "maxDiffuseDepth|diffusedepth", "Kernel"),
        ("glossyDepth", "Specular Depth", "count", 24, "Kernel", "maxGlossyDepth|glossydepth", "Kernel"),
        ("scatterDepth", "Scatter Depth", "count", 8, "Kernel", "maxScatterDepth", "Kernel"),
        ("giClamp", "GI Clamp", "number", 1000000.0, "Kernel", "giClamp", "Kernel"),
        ("rayEpsilon", "Ray Epsilon", "number", 0.0001, "Kernel", "rayepsilon", "Kernel"),
        ("filterSize", "Filter Size", "number", 1.2, "Kernel", "filtersize", "Kernel"),
        ("aoDistance", "AO Distance (Direct Lighting)", "number", 3.0, "Kernel", "aodist", "Kernel"),
        ("alphaShadows", "Alpha Shadows", "check", True, "Kernel", "alphashadows", "Kernel"),
        ("alphaChannel", "Alpha Channel", "check", False, "Kernel", "alphachannel", "Alpha"),
        ("keepEnvironment", "Keep Environment", "check", False, "Kernel", "keep_environment", "Alpha"),
        ("adaptive", "Adaptive Sampling", "check", False, "Kernel", "adaptiveSampling", "Adaptive Sampling"),
        ("noiseThreshold", "Noise Threshold", "number", 0.02, "Kernel", "noiseThreshold", "Adaptive Sampling"),
        ("minAdaptive", "Min Adaptive Samples", "count", 512, "Kernel", "minAdaptiveSamples", "Adaptive Sampling"),
        ("adaptiveGroup", "Pixel Grouping", "choice", 1, "Kernel", "adaptiveSamplingPixelGroup",
         "Adaptive Sampling"),
        ("adaptiveExposure", "Expected Exposure", "number", 0.0, "Kernel", "adaptiveSamplingExposure",
         "Adaptive Sampling"),
        ("pathTermPower", "Path Termination Power", "number", 0.3, "Kernel", "pathTermPower", "Path Tracing"),
        ("coherentRatio", "Coherent Ratio", "number", 0.0, "Kernel", "coherentRatio", "Path Tracing"),
        ("staticNoise", "Static Noise", "check", False, "Kernel", "staticNoise", "Path Tracing"),
        ("causticBlur", "Caustic Blur", "number", 0.01, "Kernel", "caustic_blur", "Path Tracing"),
        ("irradiance", "Irradiance Mode", "check", False, "Kernel", "irradiance", "Path Tracing"),
        ("nestedDielectrics", "Nested Dielectrics", "check", True, "Kernel", "nestedDielectrics", "Path Tracing"),
        ("maxOverlapping", "Max Overlapping Volumes", "count", 4, "Kernel", "maxOverlappingVolumes",
         "Path Tracing"),
        ("whiteLight", "White Light Spectrum", "choice", 1, "Kernel", "whiteLightSpectrum", "Path Tracing"),
        ("giMode", "GI Mode", "choice", 1, "Kernel", "GI_mode", "Direct Lighting"),
        ("specularDepthDl", "Specular Depth", "count", 5, "Kernel", "speculardepth", "Direct Lighting"),
        ("explorationStrength", "Exploration Strength", "number", 0.7, "Kernel", "exploration_strength", "PMC"),
        ("directImportance", "Direct Light Importance", "number", 0.1, "Kernel", "direct_light_importance",
         "PMC"),
        ("maxRejects", "Max Rejects", "count", 500, "Kernel", "maxrejects", "PMC"),
        ("parallelism", "Parallelism", "count", 4, "Kernel", "parallelism", "PMC"),
        ("workChunk", "Work Chunk Size", "count", 16, "Kernel", "workChunkSize", "PMC"),
        ("photonDepth", "Photon Depth", "count", 8, "Kernel", "maxPhotonDepth", "Photon Tracing"),
        ("gatherRadius", "Gather Radius", "number", 0.01, "Kernel", "gatherRadius", "Photon Tracing"),
        ("photonCount", "Photon Count Multiplier", "number", 4.0, "Kernel", "photonCountMultiplier",
         "Photon Tracing"),
        ("gatherSamples", "Photon Gather Samples", "count", 4, "Kernel", "photonGatherSamples",
         "Photon Tracing"),
        ("photonExploration", "Exploration Strength", "number", 0.8, "Kernel", "photonExplorationStrength",
         "Photon Tracing"),
        ("accurateColor", "Accurate Colors", "check", False, "Kernel", "accurateColor", "Photon Tracing"),
        ("infoType", "Info Channel", "choice", 7, "Kernel", "type", "Info Channels"),
        ("samplingMode", "Sampling Mode", "choice", 0, "Kernel", "samplingMode", "Info Channels"),
        ("zDepthMax", "Max Z-Depth", "number", 5.0, "Kernel", "Z_depth_max", "Info Channels"),
        ("uvMax", "UV Max", "number", 1.0, "Kernel", "UV_max", "Info Channels"),
        ("maxSpeed", "Max Speed", "number", 1.0, "Kernel", "maxSpeed", "Info Channels"),
        ("aoAlphaShadows", "AO Alpha Shadows", "check", False, "Kernel", "aoAlphaShadows", "Info Channels"),
        ("opacityThreshold", "Opacity Threshold", "number", 1.0, "Kernel", "opacity", "Info Channels"),
        ("uvSet", "UV Set", "count", 1, "Kernel", "uvSet", "Info Channels"),
        ("bump", "Bump and Normal Mapping", "check", False, "Kernel", "bump", "Info Channels"),
        ("backfaces", "Wireframe Backface Highlighting", "check", False, "Kernel", "highlightBackfaces",
         "Info Channels"),
        ("aiLightUpdate", "AI Light Update", "check", True, "Kernel", "aiLightUpdate", "Light"),
        ("lightIdAction", "Light ID Mask Action", "choice", 1, "Kernel", "globalLightIdMaskAction", "Light"),
        ("lightIds", "Light IDs", "text", "", "Kernel", "globalLightIdMask", "Light"),
        ("lightLinkInvert", "Light Linking Invert", "text", "", "Kernel", "lightPassMask", "Light"),
        ("lightSampler", "Light Sampler", "choice", 0, "Kernel", "lightSampler", "Light"),
        ("lightRays", "Direct Light Rays", "count", 1, "Kernel", "directLightRayCount", "Light"),
        ("neuralCache", "Neural Radiance Cache", "check", False, "Kernel", "neuralRadianceCache", "Light"),
        ("nrcTraining", "NRC Online Training", "check", True, "Kernel", "neuralRadianceCacheOnlineTraining",
         "Light"),
        ("nrcSamples", "NRC Samples", "count", 24, "Kernel", "neuralRadianceCacheSpp", "Light"),
        ("lodBias", "LOD Bias", "number", 0.0, "Kernel", "lodBias", "Performance"),
        ("deepEnable", "Deep Image", "check", False, "Kernel", "deepEnable", "Deep Image"),
        ("deepPasses", "Deep Render Passes", "check", False, "Kernel", "deepEnablePasses", "Deep Image"),
        ("depthSamples", "Max Depth Samples", "count", 8, "Kernel", "maxDepthSamples", "Deep Image"),
        ("depthTolerance", "Depth Tolerance", "number", 0.05, "Kernel", "depthTolerance", "Deep Image"),
        ("parallelSamples", "Parallel Samples", "count", 32, "Kernel", "parallelSamples", "Performance"),
        ("tileSamples", "Max Tile Samples", "count", 32, "Kernel", "maxTileSamples", "Performance"),
        ("minimizeTraffic", "Minimize Net Traffic", "check", True, "Kernel", "minimizeNetTraffic",
         "Performance"),
        ("maxSubd", "Max Subdivision Level", "count", 10, "Kernel", "MaxsubdLevel", "Performance"),
        ("toonAmbient", "Toon Shadow Ambient", "number", 0.5, "Kernel", "toonShadowAmbient", "Toon Shading"),
    ),
    "imager": (
        ("exposure", "Exposure", "number", 1.0, "Imager", "exposure", "Imager"),
        ("hotpixel", "Hotpixel Removal", "number", 1.0, "Imager", "hotpixel_removal", "Imager"),
        ("vignetting", "Vignetting", "number", 0.0, "Imager", "vignetting", "Imager"),
        ("saturation", "Saturation", "number", 1.0, "Imager", "saturation", "Imager"),
        ("partialAlpha", "Disable Partial Alpha", "check", False, "Imager", "disablePartialAlpha", "Imager"),
        ("dithering", "Dithering", "check", False, "Imager", "dithering", "Imager"),
        ("minDisplay", "Min Display Samples", "count", 1, "Imager", "min_display_samples", "Imager"),
        ("aces", "ACES Tone Mapping", "check", False, "Imager", "acesToneMapping", "Tone Mapping"),
        ("highlights", "Highlight Compression", "number", 0.0, "Imager", "highlightCompression", "Tone Mapping"),
        ("clipToWhite", "Clip to White", "number", 0.0, "Imager", "saturate_to_white", "Tone Mapping"),
        ("neutral", "Neutral Response", "check", False, "Imager", "neutralResponse", "Tone Mapping"),
        ("gamma", "Gamma", "number", 1.0, "Imager", "gamma", "Tone Mapping"),
        ("order", "Response, Gamma, LUT Order", "choice", 0, "Imager", "order", "Tone Mapping"),
        ("maxTonemapInterval", "Max Tone Map Interval", "count", 20, "Imager", "maxTonemapInterval",
         "Tone Mapping"),
        ("denoise", "Denoiser", "check", False, "Imager", "denoiser", "Denoiser"),
        ("denoiserType", "Denoiser Type", "choice", 0, "Denoiser", None, "Denoiser"),
        ("denoiserQuality", "Quality (Open Image Denoise)", "choice", 1, "Denoiser", "denoiserQuality",
         "Denoiser"),
        ("denoiseVolume", "Denoise Volumes (Octane AI)", "check", False, "Denoiser", "denoiseVolume",
         "Denoiser"),
        ("denoisePrefilter", "Prefilter (Open Image Denoise)", "check", False, "Denoiser", "denoisePrefilter",
         "Denoiser"),
        ("denoiseOnce", "Denoise on Completion", "check", False, "Denoiser", "denoiserOnce", "Denoiser"),
        ("minDenoiser", "Min Denoiser Samples", "count", 10, "Denoiser", "minDenoiserSamples", "Denoiser"),
        ("maxDenoiserInterval", "Max Denoiser Interval", "count", 20, "Denoiser", "maxDenoiserInterval",
         "Denoiser"),
        ("denoiserBlend", "Blend Original", "number", 0.0, "Denoiser", "denoiserOriginalBlend", "Denoiser"),
        ("upsampler", "Upsampler", "choice", 0, "Imager", "upsamplerEnabled", "Upsampler"),
        ("upsamplePercent", "Source Size", "choice", 0, "Upsampler", "upsampleSourcePercentage", "Upsampler"),
        ("post", "Post Processing", "check", False, "Postproc", "on_off", "Post Processing"),
        ("cutoff", "Cutoff", "number", 0.0, "Postproc", "cutoff", "Post Processing"),
        ("bloom", "Bloom Power", "number", 1.0, "Postproc", "bloom_power", "Post Processing"),
        ("glare", "Glare Power", "number", 1.0, "Postproc", "glare_power", "Post Processing"),
        ("glareRays", "Glare Rays", "count", 3, "Postproc", "glare_ray_amount", "Post Processing"),
        ("glareAngle", "Glare Angle", "number", 15.0, "Postproc", "glare_angle", "Post Processing"),
        ("glareBlur", "Glare Blur", "number", 0.001, "Postproc", "glare_blur", "Post Processing"),
        ("spectralIntensity", "Spectral Intensity", "number", 0.0, "Postproc", "spectral_intensity",
         "Post Processing"),
        ("spectralShift", "Spectral Shift", "number", 2.0, "Postproc", "spectral_shift", "Post Processing"),
        ("scaleWithFilm", "Scale with Film", "check", False, "Postproc", "scaleWithFilm", "Post Processing"),
        ("chromatic", "Chromatic Aberration", "number", 0.0, "Postproc", "chromaticAberrationIntensity",
         "Post Processing"),
        ("lensFlare", "Lens Flare", "number", 0.0, "Postproc", "lensFlare", "Post Processing"),
        ("lensFlareExtent", "Lens Flare Extent", "number", 1.0, "Postproc", "lensFlareExtent",
         "Post Processing"),
    ),
    "passes": (
        ("passDiffuse", "Diffuse", "check", False, "Passes", "renderPassDiffuse", "Beauty Passes"),
        ("passDiffuseDirect", "Diffuse Direct", "check", False, "Passes", "renderPassDiffuseDirect", "Beauty Passes"),
        ("passDiffuseIndirect", "Diffuse Indirect", "check", False, "Passes", "renderPassDiffuseIndirect", "Beauty Passes"),
        ("passDiffuseFilter", "Diffuse Filter", "check", False, "Passes", "renderPassDiffuseFilter", "Beauty Passes"),
        ("passReflection", "Reflection", "check", False, "Passes", "renderPassReflection", "Beauty Passes"),
        ("passReflectionDirect", "Reflection Direct", "check", False, "Passes", "renderPassReflectionDirect", "Beauty Passes"),
        ("passReflectionIndirect", "Reflection Indirect", "check", False, "Passes", "renderPassReflectionIndirect", "Beauty Passes"),
        ("passReflectionFilter", "Reflection Filter", "check", False, "Passes", "renderPassReflectionFilter", "Beauty Passes"),
        ("passRefraction", "Refraction", "check", False, "Passes", "renderPassRefraction", "Beauty Passes"),
        ("passRefractionFilter", "Refraction Filter", "check", False, "Passes", "renderPassRefractionFilter", "Beauty Passes"),
        ("passTransmission", "Transmission", "check", False, "Passes", "renderPassTransmission", "Beauty Passes"),
        ("passTransmissionFilter", "Transmission Filter", "check", False, "Passes", "renderPassTransmissionFilter", "Beauty Passes"),
        ("passEmitters", "Emission", "check", False, "Passes", "renderPassEmitters", "Beauty Passes"),
        ("passEnvironment", "Environment", "check", False, "Passes", "renderPassEnvironment", "Beauty Passes"),
        ("passSSS", "Subsurface Scattering", "check", False, "Passes", "renderPassSSS", "Beauty Passes"),
        ("passVolume", "Volume", "check", False, "Passes", "renderPassVolume", "Beauty Passes"),
        ("passVolumeEmission", "Volume Emission", "check", False, "Passes", "renderPassVolumeEmission", "Beauty Passes"),
        ("passVolumeMask", "Volume Mask", "check", False, "Passes", "renderPassVolumeMask", "Beauty Passes"),
        ("passShadow", "Shadow", "check", False, "Passes", "renderPassShadow", "Beauty Passes"),
        ("passIrradiance", "Irradiance", "check", False, "Passes", "renderPassIrradiance", "Beauty Passes"),
        ("passLightDirection", "Light Direction", "check", False, "Passes", "renderPassLightDirection", "Beauty Passes"),
        ("passNoise", "Noise", "check", False, "Passes", "renderPassNoise", "Beauty Passes"),
        ("passPostProcessing", "Post Processing", "check", False, "Passes", "renderPassPostProcessing", "Beauty Passes"),
        ("passSunLight", "Sunlight", "check", False, "Passes", "renderPassSunLight", "Light Passes"),
        ("passAmbientLight", "Environment Light", "check", False, "Passes", "renderPassAmbientLight", "Light Passes"),
        ("passLight1", "Light Pass 1", "check", False, "Passes", "renderPassLight1", "Light Passes"),
        ("passLight2", "Light Pass 2", "check", False, "Passes", "renderPassLight2", "Light Passes"),
        ("passLight3", "Light Pass 3", "check", False, "Passes", "renderPassLight3", "Light Passes"),
        ("passLight4", "Light Pass 4", "check", False, "Passes", "renderPassLight4", "Light Passes"),
        ("passLight5", "Light Pass 5", "check", False, "Passes", "renderPassLight5", "Light Passes"),
        ("passLight6", "Light Pass 6", "check", False, "Passes", "renderPassLight6", "Light Passes"),
        ("passLight7", "Light Pass 7", "check", False, "Passes", "renderPassLight7", "Light Passes"),
        ("passLight8", "Light Pass 8", "check", False, "Passes", "renderPassLight8", "Light Passes"),
        ("passZDepth", "Z-Depth", "check", False, "Passes", "renderPassZDepth", "Info Passes"),
        ("passGeometricNormal", "Geometric Normal", "check", False, "Passes", "renderPassGeometricNormal", "Info Passes"),
        ("passShadingNormal", "Shading Normal", "check", False, "Passes", "renderPassShadingNormal", "Info Passes"),
        ("passVertexNormal", "Smooth Normal", "check", False, "Passes", "renderPassVertexNormal", "Info Passes"),
        ("passTangentNormal", "Tangent Normal", "check", False, "Passes", "renderPassTangentNormal", "Info Passes"),
        ("passPosition", "Position", "check", False, "Passes", "renderPassPosition", "Info Passes"),
        ("passUvCoordinates", "UV Coordinates", "check", False, "Passes", "renderPassUvCoordinates", "Info Passes"),
        ("passMotionVector", "Motion Vector", "check", False, "Passes", "renderPassMotionVector", "Info Passes"),
        ("passMaterialId", "Material ID", "check", False, "Passes", "renderPassMaterialId", "Info Passes"),
        ("passObjectId", "Object ID", "check", False, "Passes", "renderPassObjectId", "Info Passes"),
        ("passLightPassId", "Light Pass ID", "check", False, "Passes", "renderPassLightPassId", "Info Passes"),
        ("passRenderLayerId", "Render Layer ID", "check", False, "Passes", "renderPassRenderLayerId", "Info Passes"),
        ("passRenderLayerMask", "Render Layer Mask", "check", False, "Passes", "renderPassRenderLayerMask", "Info Passes"),
        ("passWireframe", "Wireframe", "check", False, "Passes", "renderPassWireframe", "Info Passes"),
        ("passAmbientOcclusion", "Ambient Occlusion", "check", False, "Passes", "renderPassAmbientOcclusion", "Info Passes"),
        ("passOpacity", "Opacity", "check", False, "Passes", "renderPassOpacity", "Info Passes"),
        ("passRoughness", "Roughness", "check", False, "Passes", "renderPassRoughness", "Info Passes"),
        ("passIor", "IOR", "check", False, "Passes", "renderPassIor", "Info Passes"),
        ("passMetalness", "Metalness", "check", False, "Passes", "renderPassMetalness", "Info Passes"),
        ("passBakingGroupId", "Baking Group ID", "check", False, "Passes", "renderPassBakingGroupId", "Info Passes"),
        ("passObjectLayerColor", "Object Layer Color", "check", False, "Passes", "renderPassObjectLayerColor", "Info Passes"),
        ("passCryptomatteMaterialNodeName", "Material Node Name", "check", False, "Passes", "renderPassCryptomatteMaterialNodeName", "Cryptomatte"),
        ("passCryptomatteObjectNodeName", "Object Node Name", "check", False, "Passes", "renderPassCryptomatteObjectNodeName", "Cryptomatte"),
        ("passCryptomatteInstance", "Instance", "check", False, "Passes", "renderPassCryptomatteInstance", "Cryptomatte"),
        ("passLayerShadows", "Layer Shadows", "check", False, "Passes", "renderPassLayerShadows", "Render Layer Passes"),
        ("passLayerBlackShadows", "Layer Black Shadows", "check", False, "Passes", "renderPassLayerBlackShadows", "Render Layer Passes"),
        ("passLayerReflections", "Layer Reflections", "check", False, "Passes", "renderPassLayerReflections", "Render Layer Passes"),
        ("layerOn", "Render Layer", "check", False, "RenderLayer", "enabled", "Render Layer"),
        ("layerId", "Active Layer ID", "count", 1, "RenderLayer", "layerId", "Render Layer"),
        ("layerInvert", "Invert", "check", False, "RenderLayer", "invert", "Render Layer"),
        ("layerMode", "Mode", "choice", 0, "RenderLayer", "mode", "Render Layer"),
        ("cryptoBins", "Cryptomatte Bins", "count", 6, "Render AOVs", "renderPassCryptomatteCount",
         "Cryptomatte"),
        ("infoMaxSamples", "Info Pass Max Samples", "count", 128, "Render AOVs", "renderPassInfoMaxSamples",
         "Info Passes"),
    ),
    "environment": (
        ("importance", "Importance Sampling", "check", True, "Environment", "importance_sampling", "Environment"),
        ("castPhotons", "Cast Photons", "check", True, "Environment", "castPhotons", "Environment"),
        ("mediumRadius", "Medium Radius", "number", 1.0, "Environment", "mediumRadius", "Environment"),
        ("skyModel", "Sky Model", "choice", 1, "Environment", "model", "Daylight"),
        ("turbidity", "Turbidity", "number", 2.2, "Environment", "turbidity", "Daylight"),
        ("skyPower", "Power", "number", 1.0, "Environment", "power", "Daylight"),
        ("sunIntensity", "Sun Intensity", "number", 1.0, "Environment", "sunIntensity", "Daylight"),
        ("sunSize", "Sun Size", "number", 1.0, "Environment", "sun_size", "Daylight"),
        ("northOffset", "North Offset", "number", 0.0, "Environment", "northoffset", "Daylight"),
    ),
}

PAGES = tuple(FIELDS)

# Each kernel's pins (read from Octane 2027.1's kernel nodes): the Kernel page
# shows only the values the chosen kernel has (kernel_hidden).
KERNEL_PINS = {
    "pathtracing": frozenset("""
        maxsamples maxDiffuseDepth maxGlossyDepth maxScatterDepth maxOverlappingVolumes
        rayepsilon filtersize alphashadows caustic_blur giClamp nestedDielectrics
        irradiance MaxsubdLevel lodBias alphachannel keep_environment lightSampler
        aiLightUpdate globalLightIdMaskAction globalLightIdMask lightPassMask
        pathTermPower directLightRayCount coherentRatio staticNoise parallelSamples
        maxTileSamples minimizeNetTraffic neuralRadianceCache
        neuralRadianceCacheOnlineTraining neuralRadianceCacheSpp adaptiveSampling
        noiseThreshold minAdaptiveSamples adaptiveSamplingPixelGroup
        adaptiveSamplingExposure whiteLightSpectrum deepEnable deepEnablePasses
        maxDepthSamples depthTolerance toonShadowAmbient
    """.split()),
    "directlighting": frozenset("""
        maxsamples GI_mode speculardepth glossydepth diffusedepth maxOverlappingVolumes
        rayepsilon filtersize aodist aoTexture alphashadows nestedDielectrics irradiance
        MaxsubdLevel lodBias alphachannel keep_environment lightSampler aiLightUpdate
        globalLightIdMaskAction globalLightIdMask lightPassMask pathTermPower
        directLightRayCount coherentRatio staticNoise parallelSamples maxTileSamples
        minimizeNetTraffic neuralRadianceCache neuralRadianceCacheOnlineTraining
        neuralRadianceCacheSpp adaptiveSampling noiseThreshold minAdaptiveSamples
        adaptiveSamplingPixelGroup adaptiveSamplingExposure whiteLightSpectrum deepEnable
        deepEnablePasses maxDepthSamples depthTolerance toonShadowAmbient
    """.split()),
    "photontracing": frozenset("""
        maxsamples maxDiffuseDepth maxGlossyDepth maxScatterDepth maxOverlappingVolumes
        rayepsilon filtersize alphashadows caustic_blur giClamp nestedDielectrics
        irradiance MaxsubdLevel lodBias maxPhotonDepth accurateColor gatherRadius
        photonCountMultiplier photonGatherSamples photonExplorationStrength alphachannel
        keep_environment lightSampler aiLightUpdate globalLightIdMaskAction
        globalLightIdMask lightPassMask pathTermPower directLightRayCount coherentRatio
        staticNoise parallelSamples maxTileSamples minimizeNetTraffic neuralRadianceCache
        neuralRadianceCacheOnlineTraining neuralRadianceCacheSpp adaptiveSampling
        noiseThreshold minAdaptiveSamples adaptiveSamplingPixelGroup
        adaptiveSamplingExposure whiteLightSpectrum deepEnable deepEnablePasses
        maxDepthSamples depthTolerance toonShadowAmbient
    """.split()),
    "pmc": frozenset("""
        maxsamples maxDiffuseDepth maxGlossyDepth maxScatterDepth maxOverlappingVolumes
        rayepsilon filtersize alphashadows caustic_blur giClamp nestedDielectrics
        irradiance MaxsubdLevel lodBias alphachannel keep_environment lightSampler
        aiLightUpdate globalLightIdMaskAction globalLightIdMask lightPassMask
        pathTermPower directLightRayCount exploration_strength direct_light_importance
        maxrejects parallelism workChunkSize whiteLightSpectrum toonShadowAmbient
    """.split()),
    "info": frozenset("""
        maxsamples type rayepsilon filtersize aodist aoAlphaShadows opacity Z_depth_max
        UV_max uvSet maxSpeed samplingMode bump highlightBackfaces MaxsubdLevel lodBias
        alphachannel staticNoise parallelSamples maxTileSamples minimizeNetTraffic
        whiteLightSpectrum deepEnable deepEnablePasses maxDepthSamples depthTolerance
    """.split()),
}


def kernel_hidden(kernel):
    """The Kernel page's keys the kernel has no pin for (to hide them)."""
    pins = KERNEL_PINS.get(kernel)
    if pins is None:
        return []
    return [f[0] for f in FIELDS["kernel"]
            if f[5] and not any(p in pins for p in f[5].split("|"))]


def chosen_passes(values):
    """The render passes the Render Passes page turns on, as the "aovs"
    op's values ({"renderPass<Name>": True}); they are rendered besides
    the Shader Tree's Render Outputs (or the LXO's passes)."""
    vals = (values or {}).get("passes", {})
    return {f[5]: True for f in FIELDS["passes"] if f[4] == PASSES and vals.get(f[0])}


def with_passes(op, values):
    """An "aovs" op with the page's chosen passes added (a new op)."""
    chosen = chosen_passes(values)
    if not chosen:
        return op
    merged = dict(op.get("values") or {}) if op.get("on") else {}
    merged.update(chosen)
    return dict(op, on=True, values=merged)


def keys(page):
    return [f[0] for f in FIELDS[page]]


def defaults():
    return {page: {f[0]: f[3] for f in fields} for page, fields in FIELDS.items()}


def parse(page, values):
    """The page's values from command arguments (text, as a panel button
    sends them); unknown keys are left out. Raises ValueError(key)."""
    out = {}
    for key, _label, kind, _default, _node, _pin, _section in FIELDS[page]:
        if key not in values or values[key] is None:
            continue
        text = str(values[key]).strip()
        try:
            if kind == "check":
                low = text.lower()
                if low not in ("true", "false", "1", "0", "yes", "no", "on", "off"):
                    raise ValueError
                out[key] = low in ("true", "1", "yes", "on")
            elif kind == "choice":
                names = CHOICES[key]
                low = [n.lower() for n in names]
                if text.lower() in low:
                    out[key] = low.index(text.lower())
                    continue
                n = int(float(text))
                if not 0 <= n < len(names):
                    raise ValueError
                out[key] = n
            elif kind == "text":
                out[key] = light_ids_text(text) if key in LIGHT_ID_KEYS else text
            elif kind == "count":
                n = int(float(text))
                if n < 0:
                    raise ValueError
                out[key] = n
            else:
                out[key] = float(text)
        except ValueError:
            raise ValueError(key)
    return out


def _light_ids(text):
    """The light IDs a text names, as Octane's bits; raises ValueError."""
    bits = set()
    for word in (text or "").replace(",", " ").lower().split():
        if word in ("s", "sun", "sunlight"):
            bits.add(0)
        elif word in ("e", "env", "environment"):
            bits.add(1)
        else:
            lo, _, hi = word.partition("-")
            a, b = int(lo), int(hi or lo)
            if not 1 <= a <= b <= 20:
                raise ValueError(word)
            bits.update(n + 1 for n in range(a, b + 1))
    return bits


def light_ids_text(text):
    """A Light IDs field's text, tidied: "s e 1 2 3" (raises ValueError)."""
    bits = _light_ids(text)
    names = ["s"] * (0 in bits) + ["e"] * (1 in bits)
    return " ".join(names + [str(b - 1) for b in sorted(bits) if b > 1])


def light_id_mask(text):
    """The Light IDs field as Octane's mask: sunlight 1, environment 2,
    light pass ID n 2^(n+1). Text that names none is 0."""
    try:
        bits = _light_ids(text)
    except ValueError:
        return 0
    return sum(1 << b for b in bits)


def keep(page, old, new):
    """What Apply keeps: the panel sends every field, but a SPARSE field
    left at its default and never set before isn't kept (so not sent)."""
    out = {}
    for key, value in new.items():
        if key in SPARSE and key not in (old or {}) and value == _default(page, key):
            continue
        out[key] = value
    return out


def _default(page, key):
    return next(f[3] for f in FIELDS[page] if f[0] == key)


def pin_value(key, value):
    """The value Octane's pin takes: a choice's own number where it isn't
    the index."""
    if key in LIGHT_ID_KEYS:
        return light_id_mask(value)
    if key in GREY_KEYS and isinstance(value, (int, float)):
        return [float(value)] * 3
    table = CHOICE_VALUES.get(key)
    if table is not None and isinstance(value, int) and 0 <= value < len(table):
        return table[value]
    return value


def node_ops(values, seen=()):
    """One "nodepins" op per Octane node with the values of every page
    (defaults where a page wasn't applied): {node: op}. A SPARSE field goes
    in only when it has a value, or was sent before (`seen` holds such
    keys), then with its default."""
    merged = defaults()
    for page, vals in (values or {}).items():
        if page in merged:
            merged[page].update(vals)
    ops = {}
    for page, fields in FIELDS.items():
        given = (values or {}).get(page, {})
        for key, _label, _kind, _default, node, pins, _section in fields:
            if node == PASSES:
                continue        # the render passes go with the "aovs" op (chosen_passes)
            if key in SPARSE and key not in given and key not in seen:
                continue
            op = ops.get(node)
            if op is None:
                op = ops[node] = _node_op(node, merged)
            if pins:
                op["pins"][pins] = pin_value(key, merged[page][key])
    for node, (page, key, _types) in TYPE_FROM.items():
        # the value that picks the type, set without one of the node's pins
        if node not in ops and (key in (values or {}).get(page, {}) or key in seen):
            ops[node] = _node_op(node, merged)
    return ops


def _node_op(node, merged):
    nt, rt_pin = NODES[node]
    op = {"op": "nodepins", "node": node, "pins": {}}
    if node in TYPE_FROM:
        page, key, types = TYPE_FROM[node]
        i = merged[page][key]
        nt = types[i] if isinstance(i, int) and 0 <= i < len(types) else types[0]
    if nt:
        op["nt"] = nt
        if node in OWNED:
            op["owner"], op["ownerPin"] = OWNED[node]
        else:
            op["rtPin"] = rt_pin
    return op


def describe(page, values):
    """Lines for the page's status: what differs from Octane's defaults."""
    vals = dict(defaults()[page])
    vals.update((values or {}).get(page, {}))
    changed = ["%s %s" % (f[1], _fmt(vals[f[0]], f[0])) for f in FIELDS[page] if vals[f[0]] != f[3]]
    return ", ".join(changed) if changed else "Octane's defaults"


def _fmt(v, key=None):
    if key in CHOICES and isinstance(v, int) and 0 <= v < len(CHOICES[key]):
        return CHOICES[key][v]
    if isinstance(v, bool):
        return "on" if v else "off"
    if isinstance(v, float):
        return ("%.4f" % v).rstrip("0").rstrip(".")
    return str(v)


# Kept beside the pages: the render view's kernel, clay mode and preview
# size (Leo, 2026-12-18: saved with the scene like the pages' values)
VIEW = "view"
KERNEL_TYPES = ("pathtracing", "directlighting", "photontracing", "pmc", "info")   # ops.KERNELS
CLAY_MODES = ("normal", "clay", "color")                                         # viewtools.CLAY


def view_values(view):
    """The known, valid entries of a stored "view" dict."""
    if not isinstance(view, dict):
        return {}
    out = {}
    if view.get("kernel") in KERNEL_TYPES:
        out["kernel"] = view["kernel"]
    if view.get("clay") in CLAY_MODES:
        out["clay"] = view["clay"]
    scale = view.get("scale")
    if isinstance(scale, (int, float)) and not isinstance(scale, bool) and scale != 0 \
            and -16384 <= scale <= 4:
        out["scale"] = float(scale)
    return out


def encode(values):
    return json.dumps(values, sort_keys=True)


def decode(text):
    try:
        doc = json.loads(text or "")
    except ValueError:
        return {}
    if not isinstance(doc, dict):
        return {}
    out = {}
    view = view_values(doc.get(VIEW))
    if view:
        out[VIEW] = view
    for page in PAGES:
        vals = doc.get(page)
        if isinstance(vals, dict):
            known = {k: v for k, v in vals.items() if k in keys(page)}
            if known:
                out[page] = known
    return out


class Store:
    """Where the settings are kept: the render camera's tag, else a file."""

    def __init__(self, folder, tag_get=None, tag_set=None):
        self.path = os.path.join(folder, "settings.json")
        self.tag_get = tag_get
        self.tag_set = tag_set

    def load(self, camera):
        if camera is not None and self.tag_get is not None:
            try:
                vals = decode(self.tag_get(camera, TAG))
            except Exception:
                vals = {}
            if vals:
                return vals
        try:
            with open(self.path) as f:
                return decode(f.read())
        except OSError:
            return {}

    def save(self, camera, values):
        if camera is not None and self.tag_set is not None:
            try:
                self.tag_set(camera, TAG, encode(values) if values else "")
            except Exception:
                pass
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w") as f:
            f.write(json.dumps(values, indent=1, sort_keys=True))


def changed_nodes(values):
    """The nodes with a value that isn't Octane's default."""
    out = set()
    for page, vals in (values or {}).items():
        for f in FIELDS.get(page, ()):
            if f[0] in vals and (vals[f[0]] != f[3] or f[0] in SPARSE):
                out.add(f[4])
        for node, (tpage, key, _types) in TYPE_FROM.items():
            if tpage == page and key in vals:
                out.add(node)
    return out
