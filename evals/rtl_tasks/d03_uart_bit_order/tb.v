`timescale 1ns / 1ps
module hidden_tb;
    reg        clk = 1'b0;
    reg        rst = 1'b1;
    reg        start = 1'b0;
    reg  [7:0] data = 8'd0;
    wire       tx;
    wire       busy;
    integer    errors = 0;
    integer    i;
    reg  [7:0] received;

    serial_tx dut (.clk(clk), .rst(rst), .start(start), .data(data), .tx(tx), .busy(busy));

    always #5 clk = ~clk;

    task send(input [7:0] value);
        begin
            data = value;
            start = 1'b1;
            @(posedge clk);
            #1 start = 1'b0;
            if (tx !== 1'b0) begin
                $display("FAIL: no start bit for %h at t=%0t", value, $time);
                errors = errors + 1;
            end
            if (busy !== 1'b1) begin
                $display("FAIL: busy low during frame %h at t=%0t", value, $time);
                errors = errors + 1;
            end
            for (i = 0; i < 8; i = i + 1) begin
                @(posedge clk);
                #1 received[i] = tx;
            end
            if (received !== value) begin
                $display("FAIL: sent %h, line carried %h (least significant bit first) at t=%0t",
                         value, received, $time);
                errors = errors + 1;
            end
            @(posedge clk);
            #1;
            if (tx !== 1'b1) begin
                $display("FAIL: no stop bit for %h at t=%0t", value, $time);
                errors = errors + 1;
            end
            if (busy !== 1'b0) begin
                $display("FAIL: busy high after frame %h at t=%0t", value, $time);
                errors = errors + 1;
            end
        end
    endtask

    initial begin
        repeat (2) @(posedge clk);
        #1 rst = 1'b0;
        if (tx !== 1'b1) begin
            $display("FAIL: line not idle high after reset at t=%0t", $time);
            errors = errors + 1;
        end
        send(8'hA5);
        send(8'h01);
        send(8'h80);
        send(8'h3C);
        send(8'hFF);
        if (errors == 0) $display("PASS: serial_tx");
        $finish;
    end
endmodule
