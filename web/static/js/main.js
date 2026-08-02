// Socket connection
const socket = io();
const arduinoConsole = document.querySelector('.arduino-console');
const connectionStatus = document.getElementById('connection-status');

// Connection status handling
socket.on('connect', () => {
    connectionStatus.className = 'alert alert-success';
    connectionStatus.textContent = 'Connected to server';
});

socket.on('disconnect', () => {
    connectionStatus.className = 'alert alert-danger';
    connectionStatus.textContent = 'Disconnected from server';
});

// Arduino response handling
socket.on('arduino_response', (data) => {
    if (arduinoConsole) {
        // Add new response to the console
        arduinoConsole.textContent = data.data + '\n' + arduinoConsole.textContent;
        
        // Limit the number of lines displayed
        const lines = arduinoConsole.textContent.split('\n');
        if (lines.length > 20) {
            arduinoConsole.textContent = lines.slice(0, 20).join('\n');
        }
    }
});