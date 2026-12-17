module tick_divider (
    input  wire clk,
    input  wire rst,
    output wire tick
);
    reg [31:0] count;

    assign tick = (count == 32'd199);

    always @(posedge clk) begin
        if (rst)
            count <= 32'd0;
        else if (count == 32'd199)
            count <= 32'd0;
        else
            count <= count + 32'd1;
    end
endmodule
