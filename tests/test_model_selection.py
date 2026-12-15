from app.hardware import recommend_model

def test_selects_installed_model_that_fits_available_ram():
    models = [{"name": "large", "size": 20 * 1024**3}, {"name": "small", "size": 2 * 1024**3}]
    assert recommend_model(models, 8) == "small"

def test_no_model_when_none_fit():
    assert recommend_model([{"name": "large", "size": 20 * 1024**3}], 4) is None

def test_empty_model_list():
    assert recommend_model([], 8) is None
